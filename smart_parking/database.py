from contextlib import contextmanager
import logging
import uuid
from pathlib import Path
import sqlite3

from clock import timestamp, utc_now
from config import DB_PATH
from plates import lookalike_key, normalize_plate

log = logging.getLogger(__name__)

# Stored in the file as PRAGMA user_version. 0 is a database from before the
# billing history was added.
SCHEMA_VERSION = 1

# A vehicle is still on site until its exit is recorded or sent for review.
OPEN_STATUSES = ("active", "payment_pending", "paid")


@contextmanager
def write_transaction(db_path, timeout=10):
    """Let one lane at a time check the records and then change them.

    Without this, two lanes can both see "no open session" or "not paid yet"
    and both write, which duplicates the session or the charge.
    """
    connection = sqlite3.connect(db_path, timeout=timeout, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.execute("COMMIT")
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise
    finally:
        connection.close()


def _add_billing_history(connection):
    """Create the append-only table for quotes and clock warnings."""
    utc = "LIKE '____-__-__T__:__:__+00:00'"
    connection.execute(
        f"""
        CREATE TABLE IF NOT EXISTS billing_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_key TEXT NOT NULL UNIQUE,
            event_type TEXT NOT NULL,
            session_id INTEGER NOT NULL REFERENCES parking_sessions(id),
            plate_text TEXT NOT NULL,
            occurred_at_utc TEXT NOT NULL CHECK (occurred_at_utc {utc}),
            previous_fee_cents INTEGER,
            fee_cents INTEGER,
            clock_jump_seconds REAL,
            source TEXT NOT NULL,
            details TEXT NOT NULL,
            recorded_at_utc TEXT NOT NULL CHECK (recorded_at_utc {utc}),
            CHECK (event_type != 'quote' OR fee_cents IS NOT NULL),
            CHECK (event_type != 'clock_warning' OR clock_jump_seconds IS NOT NULL)
        )
        """
    )
    connection.execute("CREATE INDEX IF NOT EXISTS billing_audit_session ON billing_audit (session_id)")
    for action in ("UPDATE", "DELETE"):
        connection.execute(
            f"CREATE TRIGGER IF NOT EXISTS billing_audit_no_{action.lower()} BEFORE {action} ON billing_audit "
            "BEGIN SELECT RAISE(ABORT, 'Billing history cannot be changed.'); END"
        )
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _schema_version(connection):
    return connection.execute("PRAGMA user_version").fetchone()[0]


def _row_counts(connection):
    names = [name for (name,) in connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()]
    return {name: connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in names}


def _back_up(path):
    """Copy the database next to it and check the copy. Never replaces a file."""
    folder = path.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{path.stem}-{utc_now():%Y%m%d-%H%M%S}-before-v{SCHEMA_VERSION}"
    target, number = folder / f"{name}.db", 1
    while target.exists():
        number += 1
        target = folder / f"{name}-{number}.db"
    unfinished = target.with_suffix(".partial")
    source, copy = sqlite3.connect(path), sqlite3.connect(unfinished)
    try:
        source.backup(copy)
        if (copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                or _row_counts(copy) != _row_counts(source)):
            raise OSError("The backup of the parking records is not complete.")
        copy.close()
        unfinished.rename(target)
    finally:
        source.close()
        copy.close()
        unfinished.unlink(missing_ok=True)
    return target


def upgrade_database(db_path=DB_PATH):
    """Add what an older database is missing. Returns the backup made first, or None.

    Existing tables and rows are not touched. The write lock is held from the
    backup to the end, so no record can slip in between. If anything fails, the
    database stays exactly as it was and the upgrade can be repeated.
    """
    path = Path(db_path)
    connection = sqlite3.connect(path)
    try:
        if _schema_version(connection) >= SCHEMA_VERSION:
            return None
    finally:
        connection.close()
    backup = None
    try:
        with write_transaction(path, timeout=5) as connection:
            if _schema_version(connection) >= SCHEMA_VERSION:
                return None         # another process was faster
            backup = _back_up(path)
            _add_billing_history(connection)
    except BaseException:
        if backup is not None:      # nothing was changed, so the next attempt makes its own
            backup.unlink(missing_ok=True)
        raise
    log.info("Parking records upgraded to version %d. Backup: %s", SCHEMA_VERSION, backup)
    return backup


def initialize_database(db_path=DB_PATH):
    """Create a new database. An existing one is left as it is, see upgrade_database."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(path)

    try:
        is_new = not _row_counts(connection)
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS parking_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_token TEXT NOT NULL UNIQUE,
                plate_text TEXT NOT NULL,
                entry_time_utc TEXT NOT NULL,
                exit_time_utc TEXT,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (
                        status IN (
                            'active',
                            'payment_pending',
                            'paid',
                            'exited',
                            'review_required'
                        )
                    ),
                fee_cents INTEGER
                    CHECK (fee_cents IS NULL OR fee_cents >= 0),
                created_at_utc TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                provider_reference TEXT NOT NULL UNIQUE,
                amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
                status TEXT NOT NULL
                    CHECK (status IN ('pending', 'confirmed', 'failed', 'refunded')),
                created_at_utc TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES parking_sessions(id)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS anpr_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lane TEXT NOT NULL
                    CHECK (lane IN ('Entry', 'Exit')),
                source TEXT NOT NULL
                    CHECK (source IN ('video', 'images')),
                result TEXT NOT NULL
                    CHECK (result IN ('read', 'no_read')),
                plate_text TEXT,
                confidence REAL
                    CHECK (
                        confidence IS NULL
                        OR (confidence >= 0 AND confidence <= 1)
                    ),
                created_at_utc TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS exit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL REFERENCES parking_sessions(id),
                event_type TEXT NOT NULL CHECK (
                    event_type IN ('payment_confirmed', 'barrier_opened', 'vehicle_passed')
                ),
                created_at_utc TEXT NOT NULL,
                UNIQUE (session_id, event_type)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS exit_passage_evidence (
                session_id INTEGER PRIMARY KEY REFERENCES parking_sessions(id),
                video_sha256 TEXT NOT NULL,
                plate_text TEXT NOT NULL,
                line_y REAL NOT NULL,
                direction TEXT NOT NULL,
                opened_at_seconds REAL NOT NULL,
                confirmed_at_seconds REAL NOT NULL,
                observations_json TEXT NOT NULL,
                recorded_at_utc TEXT NOT NULL
            )
            """
        )
        if is_new:
            _add_billing_history(connection)
        connection.commit()
    finally:
        connection.close()

    return path


def create_entry_session(plate_text, db_path=DB_PATH):
    """Open a session. A paid session whose exit was never seen goes to review."""
    plate = normalize_plate(plate_text)

    now = timestamp()
    ticket_token = uuid.uuid4().hex.upper()

    with write_transaction(db_path) as connection:
        existing = connection.execute(
            """
            SELECT status
            FROM parking_sessions
            WHERE plate_text = ? AND status IN ('active', 'payment_pending')
            """,
            (plate,),
        ).fetchone()

        if existing:
            raise ValueError(
                f"{plate} already has an open parking session."
            )

        # The vehicle paid earlier and is entering again, so it must have
        # left without a recorded passage.
        connection.execute(
            """
            UPDATE parking_sessions
            SET status = 'review_required'
            WHERE plate_text = ? AND status = 'paid'
            """,
            (plate,),
        )

        cursor = connection.execute(
            """
            INSERT INTO parking_sessions (
                ticket_token,
                plate_text,
                entry_time_utc,
                status,
                created_at_utc
            )
            VALUES (?, ?, ?, 'active', ?)
            """,
            (ticket_token, plate, now, now),
        )

        session_id = cursor.lastrowid

    return {
        "id": session_id,
        "ticket_token": ticket_token,
        "plate_text": plate,
        "entry_time_utc": now,
        "status": "active",
    }


def list_open_sessions(db_path=DB_PATH):
    """Return vehicles still on site, newest first."""
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(
            """
            SELECT id, ticket_token, plate_text, entry_time_utc, status, fee_cents
            FROM parking_sessions
            WHERE status IN ('active', 'payment_pending', 'paid')
            ORDER BY id DESC
            """
        ).fetchall()
    finally:
        connection.close()
    return [dict(row) for row in rows]


def find_open_session(plate_text, db_path=DB_PATH):
    """Find a vehicle on site, allowing for look-alike OCR characters.

    An exact match wins. Otherwise a look-alike match is used only when it
    points to a single plate, so an ambiguous read is never guessed.
    """
    plate = normalize_plate(plate_text)
    sessions = list_open_sessions(db_path)
    matches = [s for s in sessions if s["plate_text"] == plate]
    if not matches:
        key = lookalike_key(plate)
        matches = [s for s in sessions if lookalike_key(s["plate_text"]) == key]
        if len({s["plate_text"] for s in matches}) != 1:
            return None
    # Prefer the session still waiting to leave over an older paid one.
    matches.sort(key=lambda s: (s["status"] == "paid", -s["id"]))
    return matches[0]


def send_to_review(ticket_token, db_path=DB_PATH):
    """Close an open session that needs a person to look at it."""
    connection = sqlite3.connect(db_path)
    try:
        with connection:
            cursor = connection.execute(
                """
                UPDATE parking_sessions
                SET status = 'review_required'
                WHERE ticket_token = ?
                  AND status IN ('active', 'payment_pending', 'paid')
                """,
                (ticket_token,),
            )
            if cursor.rowcount != 1:
                raise ValueError("That session is no longer open.")
    finally:
        connection.close()


def record_anpr_event(
    lane,
    source,
    result,
    plate_text=None,
    confidence=None,
    db_path=DB_PATH,
):
    if lane not in ("Entry", "Exit"):
        raise ValueError("Lane must be Entry or Exit.")

    if source not in ("video", "images"):
        raise ValueError("Source must be video or images.")

    if result not in ("read", "no_read"):
        raise ValueError("Result must be read or no_read.")

    plate = normalize_plate(plate_text) if plate_text else None

    if result == "read" and not plate:
        raise ValueError("A successful read needs a plate number.")

    recorded_at = timestamp()
    connection = sqlite3.connect(db_path)

    try:
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO anpr_events (
                    lane,
                    source,
                    result,
                    plate_text,
                    confidence,
                    created_at_utc
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (lane, source, result, plate, confidence, recorded_at),
            )

        return cursor.lastrowid
    finally:
        connection.close()
