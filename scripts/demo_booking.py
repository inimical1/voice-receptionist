"""Demonstration of booking, conflict detection, and cancellation flow."""
import datetime
import os
import sys
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

# Ensure root package is importable when executed directly
sys.path.insert(0, str(Path(__file__).parent.parent))

from receptionist.booking import book, cancel, check_availability
from receptionist.config import load_business_config
from receptionist.db import get_connection


def run_demo() -> None:
    # Demonstrates checking availability, booking a slot, handling conflicts, and cancelling.
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        print("DATABASE_URL is not set. Please set DATABASE_URL (e.g., export DATABASE_URL='postgresql://receptionist@127.0.0.1:5432/receptionist').")
        sys.exit(1)

    config_path = Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml"
    config = load_business_config(config_path)

    # Use a throwaway business_id so we do not interfere with real data
    throwaway_id = f"demo_{uuid.uuid4().hex[:6]}"
    tz = ZoneInfo(config.business.timezone)

    # Pick tomorrow at 09:00 AM as our simulated 'now'
    tomorrow = datetime.date.today() + datetime.timedelta(days=1)
    simulated_now = datetime.datetime.combine(tomorrow, datetime.time(9, 0), tzinfo=tz)

    print("==================================================")
    print("      Voice Receptionist - Booking Demo           ")
    print("==================================================")
    print(f"Business: {config.business.name} ({config.business.type})")
    print(f"Timezone: {config.business.timezone}")
    print(f"Throwaway Business ID: {throwaway_id}")
    print(f"Simulated current time: {simulated_now.strftime('%Y-%m-%d %H:%M %Z')}")
    print(f"Target booking date:    {tomorrow.isoformat()}")
    print("--------------------------------------------------")

    try:
        # Step 1: Check initial availability
        service_name = "Haircut"
        slots = check_availability(config, service_name, tomorrow, simulated_now, business_id=throwaway_id)
        print(f"\n[Step 1] Checking available slots for '{service_name}' on {tomorrow}:")
        print(f"Found {len(slots)} available slots.")
        sample_display = [s.strftime("%H:%M") for s in slots[:6]]
        print(f"First few available times: {', '.join(sample_display)} ...")

        chosen_slot = slots[0]
        print(f"\n[Step 2] Attempting to book the first slot: {chosen_slot.strftime('%Y-%m-%d %H:%M')}")
        result1 = book(
            config,
            service_name,
            chosen_slot,
            name="Aarav Sharma",
            phone="+91 98765 43210",
            now=simulated_now,
            business_id=throwaway_id,
        )
        if result1.ok:
            print(f"-> Booking SUCCESSFUL! Appointment ID: {result1.appointment_id}")
        else:
            print(f"-> Booking failed: {result1.error}")
            return

        # Step 3: Try to book the exact same slot again
        print(f"\n[Step 3] Attempting to book the SAME slot ({chosen_slot.strftime('%H:%M')}) for another customer:")
        result2 = book(
            config,
            service_name,
            chosen_slot,
            name="Rahul Verma",
            phone="+91 91234 56789",
            now=simulated_now,
            business_id=throwaway_id,
        )
        if not result2.ok and result2.error == "slot_taken":
            print(f"-> Conflict detected as expected! Error returned: '{result2.error}'. Double-booking prevented.")
        else:
            print(f"-> Unexpected result: ok={result2.ok}, error={result2.error}")

        # Step 4: Verify the booked slot is no longer in availability list
        slots_after_booking = check_availability(config, service_name, tomorrow, simulated_now, business_id=throwaway_id)
        assert chosen_slot not in slots_after_booking
        print(f"\n[Step 4] Verified availability: slot {chosen_slot.strftime('%H:%M')} is no longer listed as free.")

        # Step 5: Cancel the appointment
        print(f"\n[Step 5] Cancelling appointment ID {result1.appointment_id}:")
        cancel_res = cancel(result1.appointment_id)
        print(f"-> Cancellation result: '{cancel_res.status}' (ok={cancel_res.ok})")

        # Step 6: Verify the slot is free again
        slots_after_cancel = check_availability(config, service_name, tomorrow, simulated_now, business_id=throwaway_id)
        assert chosen_slot in slots_after_cancel
        print("\n[Step 6] Re-checked availability after cancellation:")
        print(f"-> Slot {chosen_slot.strftime('%H:%M')} is now FREE again!")
        print(f"Total available slots now: {len(slots_after_cancel)}")

    finally:
        # Cleanup throwaway data
        print(f"\n[Cleanup] Cleaning up throwaway test appointments for '{throwaway_id}'...")
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM appointments WHERE business_id = %s", (throwaway_id,))
            conn.commit()
        print("Cleanup complete. Demo finished successfully!\n")


if __name__ == "__main__":
    run_demo()
