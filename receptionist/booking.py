"""Appointment booking, availability lookup, and cancellation logic."""
import datetime
from dataclasses import dataclass
from zoneinfo import ZoneInfo

import psycopg
from psycopg.errors import DeadlockDetected, ExclusionViolation, SerializationFailure, UniqueViolation

from receptionist.config import BusinessConfig, Service
from receptionist.db import get_connection

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


@dataclass
class BookingResult:
    ok: bool
    appointment_id: int | None = None
    error: str | None = None
    idempotent_replay: bool = False


@dataclass
class CancelResult:
    status: str

    @property
    def ok(self) -> bool:
        # Indicates whether the appointment was successfully cancelled.
        return self.status == "ok"

    def __eq__(self, other: object) -> bool:
        # Allows comparing directly with string status values like 'ok' or 'not_found'.
        if isinstance(other, str):
            return self.status == other
        if isinstance(other, CancelResult):
            return self.status == other.status
        return False


def resolve_business_id(config: BusinessConfig, business_id: str | None = None) -> str:
    # Determines the effective business identifier from arguments, config, or business type.
    if business_id:
        return business_id
    if config.business_id:
        return config.business_id
    return config.business.type


def get_service(config: BusinessConfig, service_name: str) -> Service | None:
    # Finds a service definition from business config matching the requested name.
    target = service_name.strip().lower()
    for s in config.services:
        if s.name.strip().lower() == target:
            return s
    return None


def get_day_hours(hours_map: dict[str, str], target_date: datetime.date) -> str | None:
    # Locates the opening hours string for the day of the week of the target date.
    day_abbr = DAYS[target_date.weekday()]
    for key, hours_str in hours_map.items():
        parts = key.strip().lower().split("-")
        if len(parts) == 1 and parts[0] == day_abbr:
            return hours_str
        if len(parts) == 2:
            start_idx = DAYS.index(parts[0])
            end_idx = DAYS.index(parts[1])
            if start_idx <= end_idx:
                if start_idx <= target_date.weekday() <= end_idx:
                    return hours_str
            else:
                if target_date.weekday() >= start_idx or target_date.weekday() <= end_idx:
                    return hours_str
    return None


def is_on_15m_grid(dt: datetime.datetime) -> bool:
    # Checks whether a datetime falls on a clean 15-minute boundary without seconds.
    return dt.minute % 15 == 0 and dt.second == 0 and dt.microsecond == 0


def fetch_booked_intervals(
    conn: psycopg.Connection,
    business_id: str,
    range_start_utc: datetime.datetime,
    range_end_utc: datetime.datetime,
) -> list[tuple[datetime.datetime, datetime.datetime]]:
    # Queries the database for existing booked appointment time ranges within a window.
    query = """
        SELECT start_ts, end_ts
        FROM appointments
        WHERE business_id = %s
          AND status = 'booked'
          AND end_ts > %s
          AND start_ts < %s
    """
    with conn.cursor() as cur:
        cur.execute(query, (business_id, range_start_utc, range_end_utc))
        return [(row[0], row[1]) for row in cur.fetchall()]


def check_availability(
    config: BusinessConfig,
    service: str,
    date: datetime.date | str,
    now: datetime.datetime,
    business_id: str | None = None,
    conn: psycopg.Connection | None = None,
) -> list[datetime.datetime]:
    # Computes free 15-minute grid start times within business hours excluding past and booked slots.
    svc = get_service(config, service)
    if not svc:
        return []

    target_date = datetime.date.fromisoformat(date) if isinstance(date, str) else date
    tz = ZoneInfo(config.business.timezone)
    now_biz = now if now.tzinfo else now.replace(tzinfo=tz)
    now_biz = now_biz.astimezone(tz)

    hours_str = get_day_hours(config.business.hours, target_date)
    if not hours_str:
        return []

    open_str, close_str = hours_str.split("-")
    open_time = datetime.time.fromisoformat(open_str)
    close_time = datetime.time.fromisoformat(close_str)
    open_dt = datetime.datetime.combine(target_date, open_time, tzinfo=tz)
    close_dt = datetime.datetime.combine(target_date, close_time, tzinfo=tz)

    duration = datetime.timedelta(minutes=svc.duration_minutes)
    b_id = resolve_business_id(config, business_id)

    def search_slots(c: psycopg.Connection) -> list[datetime.datetime]:
        # Generates available slots using the provided open database connection.
        booked = fetch_booked_intervals(
            c,
            b_id,
            open_dt.astimezone(datetime.timezone.utc),
            close_dt.astimezone(datetime.timezone.utc),
        )
        available: list[datetime.datetime] = []
        curr = open_dt
        step = datetime.timedelta(minutes=15)
        while curr + duration <= close_dt:
            slot_end = curr + duration
            if curr > now_biz:
                curr_utc = curr.astimezone(datetime.timezone.utc)
                end_utc = slot_end.astimezone(datetime.timezone.utc)
                overlap = any(curr_utc < b_end and end_utc > b_start for b_start, b_end in booked)
                if not overlap:
                    available.append(curr)
            curr += step
        return available

    if conn is not None:
        return search_slots(conn)
    with get_connection() as managed_conn:
        return search_slots(managed_conn)


def book(
    config: BusinessConfig,
    service: str,
    start: datetime.datetime,
    name: str,
    phone: str,
    now: datetime.datetime,
    business_id: str | None = None,
    conn: psycopg.Connection | None = None,
    idempotency_key: str | None = None,
) -> BookingResult:
    # Validates booking constraints in code and records appointment safely in the database.
    if not name or not name.strip() or not phone or not phone.strip():
        return BookingResult(ok=False, error="invalid_input")

    svc = get_service(config, service)
    if not svc:
        return BookingResult(ok=False, error="unknown_service")

    tz = ZoneInfo(config.business.timezone)
    start_biz = start if start.tzinfo else start.replace(tzinfo=tz)
    start_biz = start_biz.astimezone(tz)
    now_biz = now if now.tzinfo else now.replace(tzinfo=tz)
    now_biz = now_biz.astimezone(tz)

    if start_biz <= now_biz:
        return BookingResult(ok=False, error="in_past")

    if not is_on_15m_grid(start_biz):
        return BookingResult(ok=False, error="not_on_grid")

    hours_str = get_day_hours(config.business.hours, start_biz.date())
    if not hours_str:
        return BookingResult(ok=False, error="outside_hours")

    open_str, close_str = hours_str.split("-")
    open_dt = datetime.datetime.combine(start_biz.date(), datetime.time.fromisoformat(open_str), tzinfo=tz)
    close_dt = datetime.datetime.combine(start_biz.date(), datetime.time.fromisoformat(close_str), tzinfo=tz)
    duration = datetime.timedelta(minutes=svc.duration_minutes)
    end_biz = start_biz + duration

    if start_biz < open_dt or end_biz > close_dt:
        return BookingResult(ok=False, error="outside_hours")

    b_id = resolve_business_id(config, business_id)
    start_utc = start_biz.astimezone(datetime.timezone.utc)
    end_utc = end_biz.astimezone(datetime.timezone.utc)
    clean_key = (idempotency_key or "").strip() or None

    def execute_booking(c: psycopg.Connection) -> BookingResult:
        # Executes idempotency lookup, conflicting slot checks, and atomic insert inside a transaction.
        with c.cursor() as cur:
            try:
                if clean_key:
                    cur.execute(
                        """
                        SELECT id FROM appointments
                        WHERE business_id = %s AND idempotency_key = %s
                        LIMIT 1
                        """,
                        (b_id, clean_key),
                    )
                    existing = cur.fetchone()
                    if existing:
                        return BookingResult(ok=True, appointment_id=existing[0], idempotent_replay=True)

                cur.execute(
                    """
                    SELECT 1 FROM appointments
                    WHERE business_id = %s
                      AND status = 'booked'
                      AND end_ts > %s
                      AND start_ts < %s
                    LIMIT 1
                    """,
                    (b_id, start_utc, end_utc),
                )
                if cur.fetchone():
                    return BookingResult(ok=False, error="slot_taken")

                if clean_key:
                    cur.execute(
                        """
                        INSERT INTO appointments (
                            business_id, service, start_ts, end_ts,
                            customer_name, customer_phone, status, idempotency_key
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 'booked', %s)
                        RETURNING id
                        """,
                        (b_id, svc.name, start_utc, end_utc, name.strip(), phone.strip(), clean_key),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO appointments (business_id, service, start_ts, end_ts, customer_name, customer_phone, status)
                        VALUES (%s, %s, %s, %s, %s, %s, 'booked')
                        RETURNING id
                        """,
                        (b_id, svc.name, start_utc, end_utc, name.strip(), phone.strip()),
                    )
                appt_id = cur.fetchone()[0]
                c.commit()
                try:
                    from receptionist.integrations import sync_booking_event
                    sync_booking_event(
                        "appointment.booked",
                        appointment_id=appt_id,
                        business_id=b_id,
                        service=svc.name,
                        start_dt=start_biz,
                        end_dt=end_biz,
                        customer_name=name.strip(),
                        customer_phone=phone.strip(),
                    )
                except Exception:
                    pass
                return BookingResult(ok=True, appointment_id=appt_id)
            except UniqueViolation:
                c.rollback()
                if clean_key:
                    cur.execute(
                        "SELECT id FROM appointments WHERE business_id = %s AND idempotency_key = %s LIMIT 1",
                        (b_id, clean_key),
                    )
                    existing = cur.fetchone()
                    if existing:
                        return BookingResult(ok=True, appointment_id=existing[0], idempotent_replay=True)
                return BookingResult(ok=False, error="slot_taken")
            except (ExclusionViolation, DeadlockDetected, SerializationFailure):
                c.rollback()
                return BookingResult(ok=False, error="slot_taken")

    if conn is not None:
        return execute_booking(conn)
    with get_connection() as managed_conn:
        return execute_booking(managed_conn)


def cancel(
    appointment_id: int,
    conn: psycopg.Connection | None = None,
    business_id: str | None = None,
) -> CancelResult:
    # Cancels a booked appointment by ID (optionally scoped to one business_id) or reports not_found.
    def execute_cancel(c: psycopg.Connection) -> CancelResult:
        # Queries appointment status and marks it cancelled within a database transaction.
        with c.cursor() as cur:
            if business_id is not None:
                cur.execute(
                    "SELECT status FROM appointments WHERE id = %s AND business_id = %s",
                    (appointment_id, business_id),
                )
            else:
                cur.execute("SELECT status FROM appointments WHERE id = %s", (appointment_id,))
            row = cur.fetchone()
            if not row:
                return CancelResult(status="not_found")
            if row[0] == "cancelled":
                return CancelResult(status="already_cancelled")
            if business_id is not None:
                cur.execute(
                    "UPDATE appointments SET status = 'cancelled' WHERE id = %s AND business_id = %s",
                    (appointment_id, business_id),
                )
            else:
                cur.execute("UPDATE appointments SET status = 'cancelled' WHERE id = %s", (appointment_id,))
            c.commit()
            return CancelResult(status="ok")

    if conn is not None:
        return execute_cancel(conn)
    with get_connection() as managed_conn:
        return execute_cancel(managed_conn)
