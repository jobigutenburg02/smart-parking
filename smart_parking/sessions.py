from uuid import uuid4

import audit
from billing import calculate_session_fee
from clock import changes, timestamp
from config import DB_PATH, TARIFF
from database import find_open_session, write_transaction
from plates import normalize_plate


def prepare_exit(plate_text, tariff=TARIFF, db_path=DB_PATH, source="manual desk", event_key=None):
    """Quote the fee for a vehicle at the exit.

    The billed stay runs from the stored entry time to this moment, the quote
    time. When the vehicle pays or crosses the line does not matter.

    Asking again while payment is pending refreshes the quote. A ticket that is
    already paid is returned unchanged, so it is never charged twice.

    Every quote is added to the billing history. `event_key` identifies the event
    behind it, so that repeating one event cannot add a second entry.
    """
    found = find_open_session(plate_text, db_path)

    if found is None:
        return None

    with write_transaction(db_path) as connection:
        # Read again now that no other lane can change the ticket.
        entry_time_utc, fee_cents, status = connection.execute(
            "SELECT entry_time_utc, fee_cents, status FROM parking_sessions WHERE id = ?",
            (found["id"],),
        ).fetchone()
        quoted_at_utc, replaced_fee_cents, entries = timestamp(), None, []
        session = {"id": found["id"], "plate_text": found["plate_text"], "entry_time_utc": entry_time_utc}
        jumps = audit.clock_entries(session, changes())

        if status in ("active", "payment_pending"):
            replaced_fee_cents = fee_cents if status == "payment_pending" else None
            fee_cents = calculate_session_fee(
                entry_time_utc,
                quoted_at_utc,
                tariff.free_minutes,
                tariff.interval_minutes,
                tariff.rate_cents,
            )
            status = "payment_pending"
            connection.execute(
                "UPDATE parking_sessions SET fee_cents = ?, status = ? WHERE id = ?",
                (fee_cents, status, found["id"]),
            )
            entries = [*jumps, audit.quote_entry(session, quoted_at_utc, replaced_fee_cents, fee_cents,
                                                 event_key or uuid4().hex, source, normalize_plate(plate_text))]
        elif status != "paid":
            raise ValueError("Session is no longer open.")
        unsaved = audit.add(connection, entries, db_path)
        # Saved jumps include those noticed before the app was restarted.
        jump_seconds = [jump.clock_jump_seconds for jump in jumps] + audit.saved_jumps(connection, found["id"])
    audit.keep(unsaved, db_path)

    return {
        "id": found["id"],
        "ticket_token": found["ticket_token"],
        "plate_text": found["plate_text"],
        "entry_time_utc": entry_time_utc,
        "exit_time_utc": None,
        "quoted_at_utc": quoted_at_utc,
        "fee_cents": fee_cents,
        "status": status,
        "replaced_fee_cents": replaced_fee_cents if replaced_fee_cents != fee_cents else None,
        "clock_warning": audit.warning_text(jump_seconds),
    }
