"""Tool definitions and executor for LLM tool calling."""
import datetime
import json
from typing import Any
from zoneinfo import ZoneInfo

import psycopg

from receptionist.booking import book as do_book
from receptionist.booking import cancel as do_cancel
from receptionist.booking import check_availability as do_check_availability
from receptionist.booking import resolve_business_id
from receptionist.config import BusinessConfig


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
    ]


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
            service = args.get("service")
            date_str = args.get("date")
            if not service or not date_str:
                return json.dumps({"ok": False, "error": "missing_arguments", "message": "Both service and date are required."})
            slots = do_check_availability(config, service, date_str, now, business_id=business_id, conn=conn)
            return json.dumps({
                "ok": True,
                "service": service,
                "date": date_str,
                "available_slots": [s.strftime("%Y-%m-%d %H:%M") for s in slots],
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
                start_dt = parse_start_time(str(args["start"]), tz)
            except (ValueError, TypeError):
                return json.dumps({"ok": False, "error": "invalid_input", "message": "Unable to parse start timestamp format."})

            res = do_book(
                config,
                str(args["service"]),
                start_dt,
                str(args["name"]),
                str(args["phone"]),
                now,
                business_id=business_id,
                conn=conn,
            )
            if res.ok:
                return json.dumps({"ok": True, "appointment_id": res.appointment_id})
            return json.dumps({"ok": False, "error": res.error})

        if tool_name == "cancel":
            appt_id = args.get("appointment_id")
            if appt_id is None or not isinstance(appt_id, int) or isinstance(appt_id, bool):
                return json.dumps({"ok": False, "error": "invalid_input", "message": "An integer appointment_id is required."})
            # Scope cancellation to the receptionist's own business so callers cannot cancel
            # another business's appointment by guessing sequential IDs.
            scoped_business_id = resolve_business_id(config, business_id)
            cancel_res = do_cancel(appt_id, conn=conn, business_id=scoped_business_id)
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

        return json.dumps({"ok": False, "error": "unknown_tool", "message": f"Tool '{tool_name}' is not recognized."})
    except Exception as exc:
        return json.dumps({"ok": False, "error": "execution_failed", "message": str(exc)})
