import sqlite3
import csv
import io

import audit
from config import DB_PATH


def get_ticket_payment_display(ticket_token, db_path=DB_PATH):
    """Return the plate and confirmed payment state for a displayed ticket."""
    if not ticket_token:
        return None

    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute(
            """
              SELECT s.plate_text, s.fee_cents, EXISTS(
                SELECT 1 FROM payments AS p
                WHERE p.session_id = s.id AND p.status = 'confirmed'
            )
            FROM parking_sessions AS s
            WHERE s.ticket_token = ?
            """,
            (ticket_token,),
        ).fetchone()
    finally:
        connection.close()

    if row is None:
        return None
    return {"plate_text": row[0], "fee_cents": row[1], "paid": bool(row[2])}

def get_dashboard_data(db_path=DB_PATH, ticket_token=None):
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row

    try:
        inside_count = connection.execute(
            """
            SELECT COUNT(*)
            FROM parking_sessions
            WHERE status IN ('active', 'payment_pending', 'paid')
            """
        ).fetchone()[0]

        exited_count = connection.execute(
            """
            SELECT COUNT(*)
            FROM parking_sessions
            WHERE status = 'exited'
               OR (status = 'review_required' AND exit_time_utc IS NOT NULL)
            """
        ).fetchone()[0]

        no_read_count = connection.execute(
            """
            SELECT COUNT(*)
            FROM anpr_events
            WHERE result = 'no_read'
            """
        ).fetchone()[0]

        revenue_minor_units = connection.execute(
            """
            SELECT COALESCE(
                SUM(
                    CASE
                        WHEN status = 'confirmed' THEN amount_cents
                        WHEN status = 'refunded' THEN -amount_cents
                        ELSE 0
                    END
                ),
                0
            )
            FROM payments
            """
        ).fetchone()[0]

        recent_rows = connection.execute(
            """
            SELECT
                id,
                ticket_token,
                plate_text,
                entry_time_utc,
                exit_time_utc,
                status,
                fee_cents,
                (
                    SELECT status
                    FROM payments
                    WHERE payments.session_id = parking_sessions.id
                    ORDER BY payments.id DESC
                    LIMIT 1
                ) AS payment_status
            FROM parking_sessions
            ORDER BY COALESCE(exit_time_utc, entry_time_utc) DESC, id DESC
            LIMIT 3
            """
        ).fetchall()

        recent_activity = [dict(row) for row in recent_rows]
        selected = None
        if ticket_token:
            selected = connection.execute(
                """
                SELECT id, ticket_token, plate_text, entry_time_utc, exit_time_utc,
                       status, fee_cents,
                       (SELECT status FROM payments WHERE session_id = parking_sessions.id
                        ORDER BY id DESC LIMIT 1) AS payment_status
                FROM parking_sessions WHERE ticket_token = ?
                """,
                (ticket_token,),
            ).fetchone()
        scan_rows = connection.execute(
            """
            SELECT
                id,
                lane,
                source,
                result,
                plate_text,
                confidence,
                created_at_utc
            FROM anpr_events
            ORDER BY id DESC
            LIMIT 5
            """
        ).fetchall()

        return {
            "inside_count": inside_count,
            "exited_count": exited_count,
            "no_read_count": no_read_count,
            "revenue_minor_units": revenue_minor_units,
            "recent_activity": recent_activity,
            "recent_reads": [dict(row) for row in scan_rows],
            "latest_session": dict(selected) if selected else (recent_activity[0] if recent_activity else None),
        }
    finally:
        connection.close()

def get_sessions_csv(db_path=DB_PATH):
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row

    try:
        rows = connection.execute(
            """
            SELECT
                s.id,
                s.ticket_token,
                s.plate_text,
                s.entry_time_utc,
                s.exit_time_utc,
                s.status,
                s.fee_cents,
                (
                    SELECT p.status
                    FROM payments AS p
                    WHERE p.session_id = s.id
                    ORDER BY p.id DESC
                    LIMIT 1
                ) AS payment_status,
                (
                    SELECT p.provider_reference
                    FROM payments AS p
                    WHERE p.session_id = s.id
                    ORDER BY p.id DESC
                    LIMIT 1
                ) AS payment_reference
            FROM parking_sessions AS s
            ORDER BY s.id
            """
        ).fetchall()
    finally:
        connection.close()

    columns = [
        "id",
        "ticket_token",
        "plate_text",
        "entry_time_utc",
        "exit_time_utc",
        "status",
        "fee_cents",
        "payment_status",
        "payment_reference",
    ]

    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    writer.writerows(dict(row) for row in rows)

    return output.getvalue()

def get_anpr_events_csv(db_path=DB_PATH):
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row

    try:
        rows = connection.execute(
            """
            SELECT
                id,
                lane,
                source,
                result,
                plate_text,
                confidence,
                created_at_utc
            FROM anpr_events
            ORDER BY id DESC
            """
        ).fetchall()
    finally:
        connection.close()

    columns = [
        "id",
        "lane",
        "source",
        "result",
        "plate_text",
        "confidence",
        "created_at_utc",
    ]

    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    writer.writerows(dict(row) for row in rows)

    return output.getvalue()


def get_billing_audit_csv(db_path=DB_PATH):
    """Return the whole billing history, oldest first, or None if it cannot be read."""
    entries = audit.history(db_path)
    if entries is None:
        return None
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=["id", *audit.COLUMNS, "recorded_at_utc", "status"])
    writer.writeheader()
    writer.writerows(sorted(entries, key=lambda entry: entry["id"]))
    return output.getvalue()


def get_exit_events_csv(db_path=DB_PATH):
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(
            """
            SELECT e.id, s.id AS session_id, s.plate_text,
                   e.event_type, e.created_at_utc, p.video_sha256,
                   p.line_y, p.direction, p.opened_at_seconds,
                   p.confirmed_at_seconds, p.observations_json
            FROM exit_events AS e
            JOIN parking_sessions AS s ON s.id = e.session_id
            LEFT JOIN exit_passage_evidence AS p
                ON p.session_id = e.session_id AND e.event_type = 'vehicle_passed'
            ORDER BY e.id
            """
        ).fetchall()
    finally:
        connection.close()
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=[
        "id", "session_id", "plate_text", "event_type", "created_at_utc",
        "video_sha256", "line_y", "direction", "opened_at_seconds",
        "confirmed_at_seconds", "observations_json",
    ])
    writer.writeheader()
    writer.writerows(dict(row) for row in rows)
    return output.getvalue()
