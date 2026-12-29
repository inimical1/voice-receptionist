"""Tool definitions and executor for LLM tool calling with strict Pydantic validation & idempotency."""
import datetime
import hashlib
import json
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from receptionist.booking import book as do_book
from receptionist.booking import cancel as do_cancel
from receptionist.booking import check_availability as do_check_availability
from receptionist.booking import resolve_business_id
from receptionist.config import BusinessConfig


class CheckAvailabilityArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")
    service: str = Field(..., min_length=1)
    date: str = Field(..., min_length=8)


class BookArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")
    service: str = Field(..., min_length=1)
    start: str = Field(..., min_length=10)
    name: str = Field(..., min_length=1)
    phone: str = Field(..., min_length=3)
    customer_confirmed: bool
    idempotency_key: str | None = None

    @field_validator("service", "start", "name", "phone")
    @classmethod
    def _non_blank(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("must not be blank")
        return s


class CancelArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")
    appointment_id: int

    @field_validator("appointment_id", mode="before")
    @classmethod
    def _reject_bool(cls, v: Any) -> Any:
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError("appointment_id must be an integer")
        return v


class TakeMessageArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(..., min_length=1)
    phone: str = Field(..., min_length=3)
    message: str = Field(..., min_length=1)

    @field_validator("name", "phone", "message")
    @classmethod
    def _non_blank(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("must not be blank")
        return s


def build_booking_idempotency_key(
    business_id: str,
    service: str,
    start_iso: str,
    phone: str,
    call_id: str | None = None,
    explicit_key: str | None = None,
) -> str:
    # Derives a deterministic idempotency key so repeated confirmations or retries never double-book.
    if explicit_key and explicit_key.strip():
        return explicit_key.strip()[:120]
    scope = (call_id or "").strip() or "global"
    raw = f"{business_id}|{scope}|{service.strip().lower()}|{start_iso}|{phone.strip()}"
    return "bk_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def get_tool_definitions() -> list[dict[str, Any]]:
    # Returns OpenAI-compatible JSON schema tool definitions for booking actions.
    return [
        {
            "type": "function",
            "function": {
                "name": "check_availability",
                "description": "Check available appointment start times for a service on a given date.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "service": {
                            "type": "string",
                            "description": "Name of the service (e.g. 'Haircut', 'Facial')",
                        },
                        "date": {
                            "type": "string",
                            "description": "Date in YYYY-MM-DD format (e.g. '2026-12-01')",
                        },
                    },
                    "required": ["service", "date"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "book",
                "description": "Book an appointment for a service at a specific start time after customer confirmation.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "service": {"type": "string", "description": "Service name to book"},
                        "start": {
                            "type": "string",
                            "description": "Start timestamp in ISO 8601 or YYYY-MM-DD HH:MM format",
                        },
                        "name": {"type": "string", "description": "Customer full name"},
                        "phone": {"type": "string", "description": "Customer phone number"},
                        "customer_confirmed": {
                            "type": "boolean",
                            "description": "Must be true only after customer explicitly confirmed all booking details",
                        },
                        "idempotency_key": {
                            "type": "string",
                            "description": "Optional unique key to make retried booking requests idempotent",
                        },
                    },
                    "required": ["service", "start", "name", "phone", "customer_confirmed"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "cancel",
                "description": "Cancel an existing appointment by its appointment ID.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "appointment_id": {"type": "integer", "description": "ID of the appointment to cancel"},
                    },
                    "required": ["appointment_id"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "handoff",
                "description": (
                    "Transfer the caller to a human team member when the request is off-topic, "
                    "is a complaint, or needs a person the receptionist cannot help with."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "reason": {
                            "type": "string",
                            "description": "Short summary of why the caller needs a human team member",
                        },
                    },
                    "required": ["reason"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "check_extension_availability",
                "description": "Check whether a team extension or department is currently available to receive a transfer.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "extension": {
                            "type": "string",
                            "description": "Extension number or department name (e.g. '200' for the manager).",
                        },
                    },
                    "required": ["extension"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "transfer_call",
                "description": (
                    "Transfer the caller to a live team member at an extension. Use after confirming the "
                    "extension is available. The call will be redirected and the receptionist leaves the call."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "extension": {
                            "type": "string",
                            "description": "Extension number to transfer to (defaults to the configured transfer_extension).",
                        },
                        "reason": {
                            "type": "string",
                            "description": "Short summary of why the caller is being transferred.",
                        },
                    },
                    "required": [],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "take_message",
                "description": "Save a voicemail message for the team when a human is not available and the caller wants a callback.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "Caller full name"},
                        "phone": {"type": "string", "description": "Caller phone number"},
                        "message": {"type": "string", "description": "Brief message or request from the caller"},
                    },
                    "required": ["name", "phone", "message"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "hangup",
                "description": "End the call politely after the caller says goodbye and no further help is needed.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "reason": {"type": "string", "description": "Short summary of why the call ended."},
                    },
                    "required": [],
                },
            },
        },
    ]


def _resolve_channel_id(call_context: dict[str, Any] | None) -> str:
    # Resolves the live Asterisk channel id from call_context (direct id or UUID lookup).
    if not call_context:
        return ""
    channel_id = str(call_context.get("channel_id") or "").strip()
    if channel_id:
        return channel_id
    call_uuid = str(call_context.get("call_uuid") or "").strip()
    if call_uuid:
        try:
            from receptionist.ari import find_channel_by_call_uuid
            channel = find_channel_by_call_uuid(call_uuid)
            if channel:
                return str(channel.get("id") or "")
        except Exception:
            pass
    return ""


def _format_slot_12h(dt: datetime.datetime) -> str:
    # Formats a slot as a 12-hour clock string (e.g. "5:00 PM") for natural spoken replies.
    hour = dt.hour % 12 or 12
    suffix = "AM" if dt.hour < 12 else "PM"
    return f"{hour}:{dt.minute:02d} {suffix}"


def parse_start_time(start_str: str, tz: ZoneInfo) -> datetime.datetime:
    # Parses an ISO format or YYYY-MM-DD HH:MM string into a timezone-aware datetime.
    clean = start_str.strip().replace(" ", "T")
    dt = datetime.datetime.fromisoformat(clean)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def execute_tool_call(
    tool_name: str,
    arguments_json: str,
    config: BusinessConfig,
    now: datetime.datetime,
    business_id: str | None = None,
    conn: psycopg.Connection | None = None,
    call_context: dict[str, Any] | None = None,
) -> str:
    # Validates tool arguments and executes booking domain actions returning JSON strings.
    try:
        args = json.loads(arguments_json)
        if not isinstance(args, dict):
            return json.dumps({"ok": False, "error": "malformed_arguments", "message": "Arguments must be a JSON object."})
    except json.JSONDecodeError:
        return json.dumps({"ok": False, "error": "malformed_arguments", "message": "Failed to decode JSON arguments."})

    tz = ZoneInfo(config.business.timezone)

    try:
        if tool_name == "check_availability":
            try:
                parsed = CheckAvailabilityArgs.model_validate(args)
            except ValidationError as exc:
                return json.dumps({"ok": False, "error": "missing_arguments", "message": str(exc.errors()[0]["msg"])})
            slots = do_check_availability(config, parsed.service, parsed.date, now, business_id=business_id, conn=conn)
            slots_12h = [_format_slot_12h(s) for s in slots]
            return json.dumps({
                "ok": True,
                "service": parsed.service,
                "date": parsed.date,
                "available_slots": [s.strftime("%Y-%m-%d %H:%M") for s in slots],
                # Human-readable 12-hour list: the voice model misreads bare 24h HH:MM lists.
                "available_slots_12h": ", ".join(slots_12h),
                "available_slots_12h_list": slots_12h,
                "note": "Speak times in 12-hour format using available_slots_12h.",
            })

        if tool_name == "book":
            required = ["service", "start", "name", "phone", "customer_confirmed"]
            for req in required:
                if req not in args:
                    return json.dumps({"ok": False, "error": "missing_arguments", "message": f"Missing required parameter '{req}'."})

            if args.get("customer_confirmed") is not True:
                return json.dumps({
                    "ok": False,
                    "error": "customer_not_confirmed",
                    "message": "Booking rejected: customer has not explicitly confirmed service, date, time, name and phone.",
                })

            try:
                parsed_book = BookArgs.model_validate(args)
            except ValidationError as exc:
                return json.dumps({"ok": False, "error": "invalid_input", "message": str(exc.errors()[0]["msg"])})

            try:
                start_dt = parse_start_time(parsed_book.start, tz)
            except (ValueError, TypeError):
                return json.dumps({"ok": False, "error": "invalid_input", "message": "Unable to parse start timestamp format."})

            scoped_biz = resolve_business_id(config, business_id)
            idem_key = build_booking_idempotency_key(
                business_id=scoped_biz,
                service=parsed_book.service,
                start_iso=start_dt.isoformat(),
                phone=parsed_book.phone,
                call_id=str((call_context or {}).get("call_id") or "") or None,
                explicit_key=parsed_book.idempotency_key,
            )

            res = do_book(
                config,
                parsed_book.service,
                start_dt,
                parsed_book.name,
                parsed_book.phone,
                now,
                business_id=business_id,
                conn=conn,
                idempotency_key=idem_key,
            )
            if res.ok:
                return json.dumps({
                    "ok": True,
                    "appointment_id": res.appointment_id,
                    "idempotency_key": idem_key,
                    "idempotent_replay": res.idempotent_replay,
                })
            return json.dumps({"ok": False, "error": res.error})

        if tool_name == "cancel":
            try:
                parsed_cancel = CancelArgs.model_validate(args)
            except ValidationError:
                return json.dumps({"ok": False, "error": "invalid_input", "message": "An integer appointment_id is required."})
            # Scope cancellation to the receptionist's own business so callers cannot cancel
            # another business's appointment by guessing sequential IDs.
            scoped_business_id = resolve_business_id(config, business_id)
            cancel_res = do_cancel(parsed_cancel.appointment_id, conn=conn, business_id=scoped_business_id)
            return json.dumps({"ok": cancel_res.ok, "status": cancel_res.status})

        if tool_name == "handoff":
            reason = str(args.get("reason") or "Caller requested a human team member").strip()
            try:
                from receptionist.settings_store import load_settings
                extension = str(load_settings().get("transfer_extension") or "").strip()
            except Exception:
                extension = ""
            return json.dumps({
                "ok": True,
                "handoff": True,
                "reason": reason,
                "message": config.handoff_message,
                "transfer_extension": extension or None,
            })

        if tool_name == "check_extension_availability":
            from receptionist.ari import endpoint_state

            extension = str(args.get("extension") or "").strip()
            if not extension:
                return json.dumps({"ok": False, "error": "missing_arguments", "message": "An extension is required."})
            state = endpoint_state(extension)
            return json.dumps({
                "ok": True,
                "extension": extension,
                "available": bool(state.get("available", False)),
                "state": state.get("state", "unknown"),
                "ari_ok": bool(state.get("ok", False)),
            })

        if tool_name == "transfer_call":
            from receptionist.ari import find_channel_by_call_uuid, transfer_channel

            try:
                from receptionist.settings_store import load_settings
                default_ext = str(load_settings().get("transfer_extension") or "").strip()
            except Exception:
                default_ext = ""
            extension = str(args.get("extension") or default_ext).strip()
            reason = str(args.get("reason") or "Caller requested a human team member").strip()
            if not extension:
                return json.dumps({"ok": False, "error": "missing_arguments", "message": "No transfer extension configured or provided."})
            channel_id = _resolve_channel_id(call_context)
            transfer_executed = False
            if channel_id:
                res = transfer_channel(channel_id, extension)
                transfer_executed = bool(res.get("ok"))
            return json.dumps({
                "ok": True,
                "transfer": True,
                "reason": reason,
                "extension": extension,
                "executed": transfer_executed,
                "message": f"Transferring you now to extension {extension}. Please hold on.",
            })

        if tool_name == "take_message":
            from receptionist.voicemail import save_voicemail

            missing = [k for k in ("name", "phone", "message") if not str(args.get(k) or "").strip()]
            if missing:
                return json.dumps({"ok": False, "error": "missing_arguments", "message": f"Missing required parameter(s): {', '.join(missing)}."})
            scoped_business_id = resolve_business_id(config, business_id)
            call_id = str((call_context or {}).get("call_id") or "") or None
            saved = save_voicemail(
                scoped_business_id,
                str(args["name"]).strip(),
                str(args["phone"]).strip(),
                str(args["message"]).strip(),
                call_id=call_id,
            )
            if saved is None:
                return json.dumps({"ok": False, "error": "storage_failed", "message": "Could not save the message right now."})
            return json.dumps({
                "ok": True,
                "voicemail_id": saved["id"],
                "message": "Your message has been saved. A team member will call you back.",
            })

        if tool_name == "hangup":
            from receptionist.ari import hangup_channel

            reason = str(args.get("reason") or "Caller finished the conversation").strip()
            channel_id = _resolve_channel_id(call_context)
            executed = False
            if channel_id:
                res = hangup_channel(channel_id)
                executed = bool(res.get("ok"))
            return json.dumps({
                "ok": True,
                "hangup": True,
                "reason": reason,
                "executed": executed,
                "message": "Thank you for calling. Goodbye!",
            })

        return json.dumps({"ok": False, "error": "unknown_tool", "message": f"Tool '{tool_name}' is not recognized."})
    except Exception as exc:
        return json.dumps({"ok": False, "error": "execution_failed", "message": str(exc)})
