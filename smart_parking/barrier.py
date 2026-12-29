import sqlite3

from clock import timestamp
from config import DB_PATH


def open_barrier(ticket_token, db_path=DB_PATH):
    connection = sqlite3.connect(db_path)

    try:
        session = connection.execute(
            """
            SELECT status
            FROM parking_sessions
            WHERE ticket_token = ?
            """,
            (ticket_token,),
        ).fetchone()

        if session is None:
            raise ValueError("Ticket was not found.")

        if session[0] != "paid":
            raise ValueError("Barrier cannot open: payment is not confirmed.")

        return {
            "ticket_token": ticket_token,
            "barrier_status": "open",
            "opened_at_utc": timestamp(),
        }
    finally:
        connection.close()
