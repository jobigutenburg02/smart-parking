"""Permanent history of quotes and clock warnings, for the operator.

The history explains fees. It never decides them, and payments do not use it.
Entries are only ever added: the database refuses to change or delete them.

If the history refuses an entry, the quote is saved anyway, and the entry goes to
the outbox: a small second database file next to the first. SQLite commits both
files together, so an entry is in the outbox exactly when its quote was saved,
even if the app is killed at that moment. The entry moves to the history as soon
as that works, also after a restart. The file only exists once it was needed.
"""

from contextlib import closing
from dataclasses import asdict, dataclass, fields
import json
import logging
from pathlib import Path
import sqlite3
from threading import Lock

from clock import ClockChange, changes, parse_utc, timestamp
from config import DB_PATH
from database import write_transaction

log = logging.getLogger(__name__)

SHORT_WAIT_SECONDS = 1.0        # history must not hold up the page when the database is busy


@dataclass(frozen=True)
class Entry:
    event_key: str              # the same event always has the same key, so it is saved once
    event_type: str             # "quote" or "clock_warning"
    session_id: int
    plate_text: str
    occurred_at_utc: str        # when the quote was made or the jump was noticed
    source: str
    details: str
    previous_fee_cents: int | None = None
    fee_cents: int | None = None
    clock_jump_seconds: float | None = None


COLUMNS = tuple(field.name for field in fields(Entry))
_INSERT = (f"INSERT INTO billing_audit ({', '.join(COLUMNS)}, recorded_at_utc) "
           f"VALUES ({', '.join(':' + name for name in COLUMNS)}, :recorded_at_utc) "
           "ON CONFLICT (event_key) DO NOTHING")

_lock = Lock()
_unsaved = {}       # (database, event key) -> entry that even the outbox refused
_handled = set()    # (database, clock change) already saved, in the history or the outbox


def quote_entry(session, quoted_at_utc, previous_fee_cents, fee_cents, event_key, source, read_as):
    """Describe one quote. `session` has the id, plate and entry time."""
    misread = f" Plate read as {read_as}." if read_as != session["plate_text"] else ""
    return Entry(f"quote:{event_key}", "quote", session["id"], session["plate_text"], quoted_at_utc, source,
                 f"Billed stay: {session['entry_time_utc']} to {quoted_at_utc}.{misread}",
                 previous_fee_cents, fee_cents)


def clock_entries(session, clock_changes):
    """Describe the clock jumps that happened while this vehicle was inside."""
    try:
        entered = parse_utc(session["entry_time_utc"])
    except ValueError:          # an unusable entry time is reported when a fee is needed
        return []
    return [Entry(f"clock:{session['id']}:{change.after.isoformat()}", "clock_warning", session["id"],
                  session["plate_text"], change.after.isoformat(timespec="seconds"), "system clock",
                  f"The system time moved from {change.before.isoformat(timespec='seconds')} to "
                  f"{change.after.isoformat(timespec='seconds')}. The computer slept, or its clock was corrected.",
                  clock_jump_seconds=round(change.seconds, 1))
            for change in clock_changes if change.affects(entered)]


# Outbox ----------------------------------------------------------------------

def outbox_path(db_path=DB_PATH):
    path = Path(db_path)
    return path.with_name(f"{path.stem}-outbox.db")


_CREATE_OUTBOX = "CREATE TABLE IF NOT EXISTS {}waiting (key TEXT PRIMARY KEY, kind TEXT NOT NULL, content TEXT NOT NULL)"
_FILL_OUTBOX = "INSERT INTO {}waiting (key, kind, content) VALUES (?, ?, ?) ON CONFLICT (key) DO NOTHING"


def _entry_row(entry):
    return entry.event_key, "entry", json.dumps(asdict(entry))


def _change_row(change):
    return f"change:{change.after.isoformat()}", "clock_change", json.dumps(
        {"before": change.before.isoformat(), "after": change.after.isoformat(), "seconds": change.seconds})


def _read_outbox(db_path):
    """Return the waiting entries and clock changes, each by its outbox key."""
    entries, clock_changes, path = {}, {}, outbox_path(db_path)
    if path.exists():
        try:
            with closing(sqlite3.connect(path, timeout=SHORT_WAIT_SECONDS)) as connection:
                for key, kind, content in connection.execute("SELECT key, kind, content FROM waiting ORDER BY rowid"):
                    values = json.loads(content)
                    if kind == "entry":
                        entries[key] = Entry(**values)
                    else:
                        clock_changes[key] = ClockChange(parse_utc(values["before"]), parse_utc(values["after"]),
                                                         values["seconds"])
        except (sqlite3.Error, ValueError, TypeError, KeyError) as error:
            log.error("The billing history outbox %s cannot be read: %s", path, error)
    return entries, clock_changes


def _attach_outbox(connection, db_path):
    """Make the outbox part of the caller's transaction."""
    if "outbox" not in [name for _, name, _ in connection.execute("PRAGMA database_list")]:
        connection.execute("ATTACH DATABASE ? AS outbox", (str(outbox_path(db_path)),))


# Writing ---------------------------------------------------------------------

def _attempt(connection, action):
    """Run a write behind a savepoint. Return the error if it failed.

    The savepoint keeps a failure here from undoing the caller's own changes.
    """
    connection.execute("SAVEPOINT audit_entry")
    try:
        action()
    except sqlite3.Error as error:
        if not connection.in_transaction:
            raise               # SQLite gave up the whole transaction, not only this write
        connection.execute("ROLLBACK TO audit_entry")
        connection.execute("RELEASE audit_entry")
        return error
    connection.execute("RELEASE audit_entry")
    return None


def _write(connection, entries, db_path, known=()):
    """Write entries to the history, or else to the outbox.

    Returns the entries that the history refused, and those that the outbox
    refused too. Entries whose keys are `known` have been reported before.
    """
    refused = []
    for entry in entries:
        values = {**asdict(entry), "recorded_at_utc": timestamp()}
        error = _attempt(connection, lambda: connection.execute(_INSERT, values))
        if error:
            if entry.event_key not in known:
                log.error("Billing history entry not saved (%s), will try again: %s", error, entry)
            refused.append(entry)
    if not refused:
        return [], []

    def fill_outbox():
        _attach_outbox(connection, db_path)
        connection.execute(_CREATE_OUTBOX.format("outbox."))
        connection.executemany(_FILL_OUTBOX.format("outbox."), [_entry_row(entry) for entry in refused])

    error = _attempt(connection, fill_outbox)
    if error:
        log.error("The billing history outbox cannot be used either (%s). Entries are kept in memory only.", error)
    return refused, refused if error else []


def add(connection, entries, db_path=DB_PATH):
    """Write entries as part of the caller's transaction, without being able to break it.

    Returns entries that could not be stored anywhere. Pass them to keep() once
    the transaction is complete.
    """
    return _write(connection, entries, db_path)[1]


def keep(entries, db_path=DB_PATH):
    """Remember entries in memory. The last resort, if even the outbox failed."""
    with _lock:
        for entry in entries:
            _unsaved[str(db_path), entry.event_key] = entry


def waiting(db_path=DB_PATH):
    """Return how many entries still have to be saved in the history."""
    with _lock:
        in_memory = {key for database, key in _unsaved if database == str(db_path)}
    stored, clock_changes = _read_outbox(db_path)
    return len(in_memory | stored.keys() | clock_changes.keys())


def _store_changes(clock_changes, db_path):
    """Put clock changes in the outbox alone, while the parking records are busy."""
    try:
        with closing(sqlite3.connect(outbox_path(db_path), timeout=SHORT_WAIT_SECONDS)) as connection, connection:
            connection.execute(_CREATE_OUTBOX.format(""))
            connection.executemany(_FILL_OUTBOX.format(""), [_change_row(change) for change in clock_changes])
    except sqlite3.Error as error:
        log.error("Clock changes could not be stored (%s). They are kept in memory only.", error)
        return False
    return True


def catch_up(db_path=DB_PATH):
    """Save new clock jumps for every vehicle inside, and entries left over from before.

    Called whenever the page is drawn. It costs almost nothing when there is
    nothing to save, and it never raises a database error.
    """
    database = str(db_path)
    noticed = changes()
    stored, stored_changes = _read_outbox(db_path)
    with _lock:
        new = [change for change in noticed if (database, change) not in _handled]
        in_memory = [entry for (name, _), entry in _unsaved.items() if name == database]
    if not (new or stored or stored_changes or in_memory):
        return
    entries = in_memory + list(stored.values())
    clock_changes = list(dict.fromkeys([*stored_changes.values(), *new]))
    try:
        with write_transaction(db_path, timeout=SHORT_WAIT_SECONDS) as connection:
            inside = connection.execute("SELECT id, plate_text, entry_time_utc FROM parking_sessions "
                                        "WHERE status IN ('active', 'payment_pending')").fetchall() if clock_changes else []
            for row in inside:
                entries += clock_entries(dict(zip(("id", "plate_text", "entry_time_utc"), row)), clock_changes)
            refused, lost = _write(connection, entries, db_path, known=stored)
            done = (stored.keys() | stored_changes.keys()) - {entry.event_key for entry in refused}
            if done:            # in the same transaction, so nothing is lost or left behind
                _attach_outbox(connection, db_path)
                connection.executemany("DELETE FROM outbox.waiting WHERE key = ?", [(key,) for key in done])
    except sqlite3.Error as error:
        log.warning("Billing history could not be updated (%s). It will be tried again.", error)
        if new and _store_changes(new, db_path):
            with _lock:
                _handled.update((database, change) for change in new)
        return
    with _lock:
        _handled.update((database, change) for change in new)
        for entry in in_memory:
            _unsaved.pop((database, entry.event_key), None)
    keep(lost, db_path)


# Reading ---------------------------------------------------------------------

def _read(db_path, query, values=()):
    """Return rows as dictionaries, or None if the history cannot be read."""
    try:
        connection = sqlite3.connect(db_path, timeout=SHORT_WAIT_SECONDS)
        connection.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in connection.execute(query, values)]
        finally:
            connection.close()
    except sqlite3.Error as error:
        log.warning("Billing history could not be read: %s", error)
        return None


def history(db_path=DB_PATH, limit=None):
    """Return entries, newest first, with the current state of their sessions."""
    return _read(db_path, "SELECT a.*, s.status FROM billing_audit AS a JOIN parking_sessions AS s "
                          "ON s.id = a.session_id ORDER BY a.occurred_at_utc DESC, a.id DESC LIMIT ?",
                 (-1 if limit is None else limit,))


def saved_jumps(connection, session_id):
    """Return the clock jumps saved for a session, in seconds."""
    try:
        return [seconds for (seconds,) in connection.execute(
            "SELECT clock_jump_seconds FROM billing_audit WHERE session_id = ? AND event_type = 'clock_warning'",
            (session_id,))]
    except sqlite3.Error as error:
        log.warning("Saved clock warnings could not be read: %s", error)
        return []


def jumps_by_session(db_path=DB_PATH):
    """Return the largest clock jump of every session that has a clock warning."""
    rows = _read(db_path, "SELECT session_id, MAX(ABS(clock_jump_seconds)) AS seconds FROM billing_audit "
                          "WHERE event_type = 'clock_warning' GROUP BY session_id")
    return {row["session_id"]: row["seconds"] for row in rows or ()}


def open_warnings(db_path=DB_PATH):
    """Return clock warnings of vehicles that are inside and have not paid yet."""
    return _read(db_path, "SELECT a.session_id, a.plate_text, MAX(ABS(a.clock_jump_seconds)) AS seconds "
                          "FROM billing_audit AS a JOIN parking_sessions AS s ON s.id = a.session_id "
                          "WHERE a.event_type = 'clock_warning' AND s.status IN ('active', 'payment_pending') "
                          "GROUP BY a.session_id ORDER BY a.session_id") or []


def warning_text(jumps):
    """Explain clock jumps of the given sizes to the operator, or return None."""
    if not jumps:
        return None
    largest = max(abs(seconds) for seconds in jumps)
    size = f"{largest / 60:.0f} min" if largest >= 60 else f"{largest:.0f} s"
    return f"The computer slept or its clock was corrected by about {size} during this stay. Check the fee."
