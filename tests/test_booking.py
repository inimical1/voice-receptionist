"""Integration and concurrency tests for appointment booking and availability."""
import datetime
import os
import threading
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from receptionist.booking import (
    BookingResult,
    book,
    cancel,
    check_availability,
)
from receptionist.config import load_business_config
from receptionist.db import get_connection

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set.")


@pytest.fixture
def salon_config():
    # Loads the default salon business configuration for test assertions.
    path = Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml"
    return load_business_config(path)


@pytest.fixture
def business_id():
    # Provides a unique business identifier per test and cleans up its appointments on completion.
    b_id = f"test_{uuid.uuid4().hex[:8]}"
    yield b_id
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM appointments WHERE business_id = %s", (b_id,))
        conn.commit()


def test_valid_booking(salon_config, business_id):
    # Verifies that a valid appointment booking succeeds and returns a positive appointment id.
    tz = ZoneInfo(salon_config.business.timezone)
    slot = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=tz)
    now = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=tz)

    res = book(
        salon_config,
        "Haircut",
        slot,
        "Alice Smith",
        "+919876543210",
        now,
        business_id=business_id,
    )
    assert res.ok is True
    assert isinstance(res.appointment_id, int)


def test_rejected_bookings(salon_config, business_id):
    # Verifies that invalid booking requests are properly rejected with expected error codes.
    tz = ZoneInfo(salon_config.business.timezone)
    slot = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=tz)
    now = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=tz)

    # 1. Invalid input (empty name or phone)
    res_input = book(salon_config, "Haircut", slot, "", "+919876543210", now, business_id=business_id)
    assert res_input.ok is False
    assert res_input.error == "invalid_input"

    # 2. Unknown service
    res_svc = book(salon_config, "Rocket Science", slot, "Bob", "+919876543210", now, business_id=business_id)
    assert res_svc.ok is False
    assert res_svc.error == "unknown_service"

    # 3. In the past
    past_now = datetime.datetime(2026, 12, 1, 11, 0, tzinfo=tz)
    res_past = book(salon_config, "Haircut", slot, "Bob", "+919876543210", past_now, business_id=business_id)
    assert res_past.ok is False
    assert res_past.error == "in_past"

    # 4. Outside hours (e.g., 08:00 AM when salon opens at 10:00 AM)
    early_slot = datetime.datetime(2026, 12, 1, 8, 0, tzinfo=tz)
    early_now = datetime.datetime(2026, 12, 1, 7, 0, tzinfo=tz)
    res_early = book(salon_config, "Haircut", early_slot, "Bob", "+919876543210", early_now, business_id=business_id)
    assert res_early.ok is False
    assert res_early.error == "outside_hours"

    # 5. Off-grid time (e.g., 10:07 AM instead of 10:00 or 10:15)
    off_grid = datetime.datetime(2026, 12, 1, 10, 7, tzinfo=tz)
    res_grid = book(salon_config, "Haircut", off_grid, "Bob", "+919876543210", now, business_id=business_id)
    assert res_grid.ok is False
    assert res_grid.error == "not_on_grid"


def test_slot_taken(salon_config, business_id):
    # Verifies that booking an already occupied slot returns error code slot_taken.
    tz = ZoneInfo(salon_config.business.timezone)
    slot = datetime.datetime(2026, 12, 1, 14, 0, tzinfo=tz)
    now = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=tz)

    first = book(salon_config, "Haircut", slot, "Alice", "+919876543210", now, business_id=business_id)
    assert first.ok is True

    second = book(salon_config, "Haircut", slot, "Bob", "+919876543211", now, business_id=business_id)
    assert second.ok is False
    assert second.error == "slot_taken"


def test_cancelled_slot_rebooking(salon_config, business_id):
    # Confirms that cancelling a booking frees the slot for subsequent bookings.
    tz = ZoneInfo(salon_config.business.timezone)
    slot = datetime.datetime(2026, 12, 1, 15, 0, tzinfo=tz)
    now = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=tz)

    first = book(salon_config, "Haircut", slot, "Alice", "+919876543210", now, business_id=business_id)
    assert first.ok is True

    cancel_res = cancel(first.appointment_id)
    assert cancel_res.ok is True
    assert cancel_res.status == "ok"

    # Second booking for the same slot should now succeed
    second = book(salon_config, "Haircut", slot, "Bob", "+919876543211", now, business_id=business_id)
    assert second.ok is True

    # Attempting to cancel the first appointment again should return already_cancelled
    re_cancel = cancel(first.appointment_id)
    assert re_cancel.status == "already_cancelled"


def test_cancel_scoped_to_business_id(salon_config, business_id):
    # Confirms a cancellation scoped to another business_id cannot touch this business's appointment.
    tz = ZoneInfo(salon_config.business.timezone)
    slot = datetime.datetime(2026, 12, 1, 17, 0, tzinfo=tz)
    now = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=tz)

    booked = book(salon_config, "Haircut", slot, "Alice", "+919876543210", now, business_id=business_id)
    assert booked.ok is True

    other_business = cancel(booked.appointment_id, business_id="someone-elses-business")
    assert other_business.status == "not_found"

    own_business = cancel(booked.appointment_id, business_id=business_id)
    assert own_business.ok is True
    assert own_business.status == "ok"


def test_availability_excludes_booked_slots(salon_config, business_id):
    # Checks that booking a slot removes it from the list of available times.
    tz = ZoneInfo(salon_config.business.timezone)
    target_date = datetime.date(2026, 12, 1)  # Tuesday, 10:00 - 20:00
    now = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=tz)

    free_before = check_availability(salon_config, "Haircut", target_date, now, business_id=business_id)
    target_slot = datetime.datetime(2026, 12, 1, 11, 0, tzinfo=tz)
    assert target_slot in free_before

    booking = book(salon_config, "Haircut", target_slot, "Alice", "+919876543210", now, business_id=business_id)
    assert booking.ok is True

    free_after = check_availability(salon_config, "Haircut", target_date, now, business_id=business_id)
    assert target_slot not in free_after


def test_concurrency_race_condition(salon_config, business_id):
    # Verifies that concurrent attempts to book the same slot yield exactly one winner and one slot_taken.
    tz = ZoneInfo(salon_config.business.timezone)
    slot = datetime.datetime(2026, 12, 1, 16, 0, tzinfo=tz)
    now = datetime.datetime(2026, 12, 1, 12, 0, tzinfo=tz)
    barrier = threading.Barrier(2)
    results: list[BookingResult | None] = [None, None]

    def worker(idx: int):
        # Worker thread that synchronizes on barrier and attempts booking with its own connection.
        conn = get_connection()
        try:
            barrier.wait()
            results[idx] = book(
                salon_config,
                "Haircut",
                slot,
                f"Customer {idx}",
                "+919876543210",
                now,
                business_id=business_id,
                conn=conn,
            )
        finally:
            conn.close()

    t1 = threading.Thread(target=worker, args=(0,))
    t2 = threading.Thread(target=worker, args=(1,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    ok_count = sum(1 for r in results if r and r.ok)
    fail_count = sum(1 for r in results if r and not r.ok)
    assert ok_count == 1
    assert fail_count == 1

    failed = [r for r in results if r and not r.ok][0]
    assert failed.error == "slot_taken"

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM appointments WHERE business_id = %s AND status = 'booked'",
                (business_id,),
            )
            assert cur.fetchone()[0] == 1
