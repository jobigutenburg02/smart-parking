import uuid

from clock import timestamp
from config import DB_PATH
from database import write_transaction

def simulate_payment(ticket_token, approved=True, db_path=DB_PATH):
    with write_transaction(db_path) as connection:
        session = connection.execute(
            """
            SELECT id, fee_cents, status
            FROM parking_sessions
            WHERE ticket_token = ?
            """,
            (ticket_token,),
        ).fetchone()

        if session is None:
            raise ValueError("Ticket was not found.")

        session_id, amount_cents, session_status = session

        if session_status != "payment_pending":
            raise ValueError("Ticket is not waiting for payment.")

        if amount_cents is None:
            raise ValueError("No fee has been set for this ticket.")

        payment_status = "confirmed" if approved else "failed"
        provider_reference = f"SIM-{uuid.uuid4().hex[:12].upper()}"
        created_at_utc = timestamp()

        connection.execute(
            """
            INSERT INTO payments (
                session_id,
                provider_reference,
                amount_cents,
                status,
                created_at_utc
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                session_id,
                provider_reference,
                amount_cents,
                payment_status,
                created_at_utc,
            ),
        )

        if approved:
            connection.execute(
                """
                UPDATE parking_sessions
                SET status = 'paid'
                WHERE id = ? AND status = 'payment_pending'
                """,
                (session_id,),
            )

    return {
        "ticket_token": ticket_token,
        "provider_reference": provider_reference,
        "amount_cents": amount_cents,
        "status": payment_status,
        "created_at_utc": created_at_utc,
    }
