"""Simulated payment, barrier and passage events for the parking demo."""

import json
import re
import sqlite3

from barrier import open_barrier
from clock import timestamp
from config import DB_PATH
from database import write_transaction
from payments import simulate_payment
from passage_detection import validate_crossing


def start_simulated_exit(ticket_token, approved=True, db_path=DB_PATH):
    """Confirm the simulated payment before opening the demo barrier.

    Repeating the call never charges again. The amount and time returned are the
    ones recorded with the payment.
    """
    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute(
            "SELECT id, status FROM parking_sessions WHERE ticket_token = ?",
            (ticket_token,),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        raise ValueError("Ticket was not found.")
    session_id, status = row
    if status == "payment_pending":
        payment = simulate_payment(ticket_token, approved=approved, db_path=db_path)
        if payment["status"] != "confirmed":
            return {"status": "payment_failed", "amount_cents": payment["amount_cents"],
                    "recorded_at_utc": payment["created_at_utc"]}
    elif status != "paid":
        raise ValueError("Ticket is not ready for payment or barrier opening.")

    with write_transaction(db_path) as connection:
        payment = connection.execute(
            """SELECT created_at_utc, amount_cents FROM payments
               WHERE session_id = ? AND status = 'confirmed'
               ORDER BY id DESC LIMIT 1""", (session_id,),
        ).fetchone()
        if payment is None:
            raise ValueError("No confirmed payment was found.")
        paid_at_utc, amount_cents = payment
        connection.execute(
            "INSERT OR IGNORE INTO exit_events (session_id, event_type, created_at_utc) VALUES (?, ?, ?)",
            (session_id, "payment_confirmed", paid_at_utc),
        )
        opened = connection.execute(
            "SELECT created_at_utc FROM exit_events WHERE session_id = ? AND event_type = 'barrier_opened'",
            (session_id,),
        ).fetchone()
        if not opened:
            barrier = open_barrier(ticket_token, db_path=db_path)
            connection.execute(
                "INSERT INTO exit_events (session_id, event_type, created_at_utc) VALUES (?, ?, ?)",
                (session_id, "barrier_opened", barrier["opened_at_utc"]),
            )
    return {"status": "barrier_open", "amount_cents": amount_cents, "recorded_at_utc": paid_at_utc}


def _save_passage(connection, session_id, evidence, video_digest, left_at):
    connection.execute(
        """INSERT INTO exit_passage_evidence (
            session_id, video_sha256, plate_text, line_y, direction,
            opened_at_seconds, confirmed_at_seconds, observations_json, recorded_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (session_id, video_digest, evidence["plate_text"], evidence["line_y"],
         evidence["direction"], evidence["opened_at"], evidence["passed_at"],
         json.dumps(evidence["observations"], separators=(",", ":")), left_at),
    )
    connection.execute(
        "INSERT INTO exit_events (session_id, event_type, created_at_utc) VALUES (?, ?, ?)",
        (session_id, "vehicle_passed", left_at),
    )


def record_vehicle_passage(ticket_token, evidence, video_digest, db_path=DB_PATH):
    """Save a validated crossing of the passage line.

    A paid vehicle becomes 'exited'. A vehicle that crosses while payment is
    still pending becomes 'review_required' with its exit time, so the unpaid
    exit stays visible instead of being counted as a normal one.
    """
    if not isinstance(video_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", video_digest):
        raise ValueError("A video fingerprint is required for passage.")
    with write_transaction(db_path) as connection:
        row = connection.execute(
            "SELECT id, status, plate_text FROM parking_sessions WHERE ticket_token = ?", (ticket_token,),
        ).fetchone()
        if row is None:
            raise ValueError("Ticket was not found.")
        session_id, status, plate_text = row
        if not validate_crossing(evidence, plate_text):
            raise ValueError("The ticket's plate was not confirmed crossing the passage line.")
        existing = connection.execute(
            "SELECT video_sha256 FROM exit_passage_evidence WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if existing and existing[0] == video_digest and status in ("exited", "review_required"):
            return {"status": status}
        opened = connection.execute(
            "SELECT 1 FROM exit_events WHERE session_id = ? AND event_type = 'barrier_opened'",
            (session_id,),
        ).fetchone()
        if status == "paid" and opened:
            new_status = "exited"
        elif status == "payment_pending":
            new_status = "review_required"
        else:
            raise ValueError("Passage requires a quoted ticket, and an open barrier once it is paid.")
        left_at = timestamp()
        _save_passage(connection, session_id, evidence, video_digest, left_at)
        connection.execute(
            "UPDATE parking_sessions SET status = ?, exit_time_utc = ? WHERE id = ? AND status = ?",
            (new_status, left_at, session_id, status),
        )
    return {"status": new_status, "exit_time_utc": left_at}
