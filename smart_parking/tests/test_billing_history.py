"""The permanent history of quotes and clock warnings, and the upgrade that adds it."""

import csv
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

import audit
from clock import parse_utc, use_clock
from database import create_entry_session, initialize_database, upgrade_database
from exit_workflow import start_simulated_exit
from lane_controller import LaneController
from reports import get_billing_audit_csv
from sessions import prepare_exit
from test_billing_audit import FinishedRun, exit_lane, hands, ticket     # noqa: F401
from test_parking_records import together
from test_timestamps import INDIA, Hands, lane_events, leave, rows
from ui.state import ParkingState

HERE = Path(__file__).resolve().parent
PLATE = "51F22029"
TABLES = ("parking_sessions", "payments", "anpr_events", "exit_events", "exit_passage_evidence")


@pytest.fixture(autouse=True)
def nothing_waiting():
    yield
    audit._unsaved.clear()
    audit._handled.clear()


def quotes(db):
    return rows(db, "SELECT previous_fee_cents, fee_cents FROM billing_audit WHERE event_type = 'quote' ORDER BY id")


def warnings(db):
    return rows(db, "SELECT plate_text, clock_jump_seconds FROM billing_audit "
                    "WHERE event_type = 'clock_warning' ORDER BY id")


def break_history(db):
    """Make every write to the history fail, as a damaged table would."""
    rows(db, "CREATE TRIGGER broken BEFORE INSERT ON billing_audit "
             "BEGIN SELECT RAISE(ABORT, 'simulated failure'); END")


# What is recorded ---------------------------------------------------------------

def test_every_quote_of_a_vehicle_is_kept_even_after_payment_and_exit(db, hands):
    create_entry_session(PLATE, db)
    for hours in (1, 2, 1):                     # read three times without paying: 1, 3 and 4 hours inside
        hands.passes(hours * 3600)
        lane = exit_lane(db, approve=False)
        for event in lane_events(PLATE)[:2]:
            lane.apply(event)
    lane.approve_payments = True
    lane.pay(lane.tickets["v"])
    lane.apply(lane_events(PLATE)[2])
    assert ticket(db) == ("exited", 2000)
    assert quotes(db) == [(None, 500), (500, 1500), (1500, 2000)]
    entry = audit.history(db)[0]
    assert (entry["session_id"], entry["plate_text"], entry["source"]) == (1, PLATE, "exit lane")
    assert entry["occurred_at_utc"] == "2026-12-28T10:30:00+00:00"
    assert entry["details"] == "Billed stay: 2026-12-28T06:30:00+00:00 to 2026-12-28T10:30:00+00:00."
    assert entry["status"] == "exited"


def test_look_alike_reading_and_manual_desk_are_named(db, hands):
    create_entry_session(PLATE, db)
    hands.passes(3600)
    exit_lane(db).apply(lane_events("S1F22029")[0])
    prepare_exit(PLATE, db_path=db)
    desk, lane = audit.history(db)
    assert "Plate read as S1F22029." in lane["details"] and lane["plate_text"] == PLATE
    assert desk["source"] == "manual desk" and "read as" not in desk["details"]


def test_paid_ticket_adds_no_quote(db, hands):
    create_entry_session(PLATE, db)
    hands.passes(3600)
    leave(db, PLATE)
    prepare_exit(PLATE, db_path=db)
    create_entry_session(PLATE, db)
    assert quotes(db) == [(None, 500)]


def test_clock_warning_is_saved_for_every_vehicle_inside_and_no_other(db, hands):
    for plate in ("GONE0001", PLATE, "51G51008"):
        create_entry_session(plate, db)
    hands.passes(1800)
    leave(db, "GONE0001")
    hands.passes(60)
    hands.jump(7200)
    audit.catch_up(db)
    hands.passes(5)
    create_entry_session("LATE0004", db)
    audit.catch_up(db)
    assert prepare_exit("LATE0004", db_path=db)["clock_warning"] is None
    assert warnings(db) == [(PLATE, 7200.0), ("51G51008", 7200.0)]
    entry = next(e for e in audit.history(db) if e["event_type"] == "clock_warning")
    assert entry["occurred_at_utc"] == "2026-12-28T09:01:00+00:00"
    assert "from 2026-12-28T07:01:00+00:00 to 2026-12-28T09:01:00+00:00" in entry["details"]
    assert [w["plate_text"] for w in audit.open_warnings(db)] == [PLATE, "51G51008"]
    leave(db, PLATE)
    assert [w["plate_text"] for w in audit.open_warnings(db)] == ["51G51008"]
    assert len(warnings(db)) == 2               # the warning itself stays


def test_history_is_stored_in_utc_and_cannot_be_changed(db, hands):
    create_entry_session(PLATE, db)
    hands.jump(-7200)
    hands.passes(7200 + 3600)
    prepare_exit(PLATE, db_path=db)
    for entry in audit.history(db):
        for name in ("occurred_at_utc", "recorded_at_utc"):
            assert entry[name].endswith("+00:00") and parse_utc(entry[name])
    for change in ("UPDATE billing_audit SET fee_cents = 1", "DELETE FROM billing_audit"):
        with pytest.raises(sqlite3.IntegrityError, match="cannot be changed"):
            rows(db, change)
    with pytest.raises(sqlite3.IntegrityError):     # a local time is refused by the table itself
        rows(db, "INSERT INTO billing_audit (event_key, event_type, session_id, plate_text, occurred_at_utc, fee_cents, "
                 "source, details, recorded_at_utc) VALUES ('k', 'quote', 1, 'X', '2026-12-28T12:00:00+05:30', 1, '', '', "
                 "'2026-12-28T12:00:00+00:00')")


# Repeated events -------------------------------------------------------------------

def test_repeated_events_add_one_entry(db, hands):
    create_entry_session(PLATE, db)
    hands.passes(60)
    hands.jump(3600)
    lane = exit_lane(db)
    for _ in range(3):
        for event in lane_events(PLATE):
            lane.apply(event)
        audit.catch_up(db)
    assert quotes(db) == [(None, 500)] and len(warnings(db)) == 1


def test_same_event_delivered_again_or_at_once_is_saved_once(db, hands):
    create_entry_session(PLATE, db)
    hands.passes(60)
    hands.jump(3600)
    assert together(6, lambda: prepare_exit(PLATE, db_path=db, event_key="run:event")) == []
    assert together(6, lambda: (audit._handled.clear(), audit.catch_up(db))) == []
    assert len(quotes(db)) == 1 and len(warnings(db)) == 1


# Failures ------------------------------------------------------------------------------

def test_payment_succeeds_when_the_history_is_broken(db, hands):
    create_entry_session(PLATE, db)
    hands.passes(1800)
    hands.jump(1800)
    break_history(db)
    state = ParkingState(run=FinishedRun(lane_events(PLATE)), lane=exit_lane(db))
    state.apply(list(state.run.events))
    assert ticket(db) == ("exited", 500)
    assert rows(db, "SELECT status, amount_cents FROM payments") == [("confirmed", 500)]
    assert [notice.level for _, notice in state.log] == ["success", "warning", "warning"]
    assert "paid Rs 5. Barrier open." in state.log[1][1].text and "Check the fee" in state.log[1][1].text
    assert audit.history(db) == [] and audit.waiting(db) == 2

    rows(db, "DROP TRIGGER broken")
    hands.passes(600)
    audit.catch_up(db)
    audit.catch_up(db)
    assert audit.waiting(db) == 0 and quotes(db) == [(None, 500)] and len(warnings(db)) == 1
    quote = next(entry for entry in audit.history(db) if entry["event_type"] == "quote")
    assert quote["occurred_at_utc"] == "2026-12-28T07:30:00+00:00"      # the time of the quote
    assert quote["recorded_at_utc"] == "2026-12-28T07:40:00+00:00"      # saved ten minutes later


def test_payment_succeeds_when_the_history_table_is_missing(db, hands):
    create_entry_session(PLATE, db)
    rows(db, "DROP TABLE billing_audit")
    hands.passes(3600)
    leave(db, PLATE)
    assert ticket(db) == ("exited", 500) and audit.waiting(db) == 1
    assert audit.history(db) is None and audit.jumps_by_session(db) == {} and audit.open_warnings(db) == []
    assert get_billing_audit_csv(db) is None


def test_locked_database_delays_the_history_but_not_the_page(db, hands, monkeypatch):
    monkeypatch.setattr(audit, "SHORT_WAIT_SECONDS", 0.1)
    create_entry_session(PLATE, db)
    hands.passes(60)
    hands.jump(3600)
    blocker = sqlite3.connect(db, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    started = time.monotonic()
    audit.catch_up(db)                          # must neither fail nor wait long
    assert time.monotonic() - started < 2 and warnings(db) == []
    blocker.execute("ROLLBACK")
    blocker.close()
    audit.catch_up(db)
    assert warnings(db) == [(PLATE, 3600.0)]


def test_quote_refused_by_a_locked_database_is_recorded_once_when_repeated(db, hands, monkeypatch):
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.1}))
    create_entry_session(PLATE, db)
    hands.passes(3600)
    state = ParkingState(run=FinishedRun(lane_events(PLATE)), lane=exit_lane(db))
    blocker = connect(db, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    for _ in range(3):
        state.apply(list(state.run.events))
    blocker.execute("ROLLBACK")
    blocker.close()
    assert audit.waiting(db) == 0               # a quote that was never made leaves no trace
    state.apply(list(state.run.events))
    assert ticket(db) == ("exited", 500) and quotes(db) == [(None, 500)]


def test_quote_that_is_rolled_back_leaves_no_history(db, hands, monkeypatch):
    create_entry_session(PLATE, db)
    hands.passes(3600)
    break_history(db)

    def fail(*values):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(audit, "saved_jumps", fail)
    with pytest.raises(sqlite3.OperationalError):
        prepare_exit(PLATE, db_path=db)
    assert ticket(db) == ("active", None) and audit.waiting(db) == 0


# Restarts --------------------------------------------------------------------------------

STEP = """
import json, sys
sys.path[:0] = sys.argv[1:3]
import audit
from clock import Clock, use_clock
from database import create_entry_session
from lane_controller import LaneController
from test_timestamps import lane_events
times = [float(value) for value in sys.argv[5].split(",")]      # wall, monotonic, wall, monotonic, ...
now = [0]
clock = Clock(lambda: round(times[now[0]] * 1e9), lambda: round(times[now[0] + 1] * 1e9), lambda: None)
db, plate = sys.argv[3], "51F22029"
with use_clock(clock):
    if sys.argv[4] == "enter then jump":
        create_entry_session(plate, db)
        now[0] = 2
        audit.catch_up(db)
    else:
        lane = LaneController("Exit", "a" * 64, approve_payments=sys.argv[4] == "pay", db_path=db)
        texts = [lane.apply(event).text for event in lane_events(plate)[:2]]
        print(json.dumps([lane.tickets["v"]["clock_warning"], texts]))
"""


def in_new_process(db, action, *times):
    """Run one step in its own Python process, as after a real restart."""
    from datetime import datetime

    values = [str(datetime.fromisoformat(t).replace(tzinfo=INDIA).timestamp()) if isinstance(t, str) else str(t)
              for t in times]
    result = subprocess.run([sys.executable, "-c", STEP, str(HERE.parent), str(HERE), str(db), action,
                             ",".join(values)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr[-800:]
    return json.loads(result.stdout) if result.stdout else None


def test_quotes_and_clock_warnings_survive_restarts(db):
    # The car enters at 10:00. A minute later the clock jumps ahead by two hours.
    in_new_process(db, "enter then jump", "2026-12-28 10:00:00", 5000, "2026-12-28 12:01:00", 5060)
    assert warnings(db) == [(PLATE, 7200.0)]
    # Neither of the next two processes can know about the jump, except from the database.
    first, _ = in_new_process(db, "decline", "2026-12-28 12:30:00", 12)
    second, texts = in_new_process(db, "pay", "2026-12-28 14:30:00", 7)
    assert "about 120 min" in first and "about 120 min" in second
    assert "Fee updated from Rs 15 to Rs 25." in texts[0] and "paid Rs 25" in texts[1] and "Check the fee" in texts[1]
    assert quotes(db) == [(None, 1500), (1500, 2500)]
    exported = list(csv.DictReader(io.StringIO(get_billing_audit_csv(db))))
    assert [row["event_type"] for row in exported] == ["clock_warning", "quote", "quote"]
    assert exported[0]["occurred_at_utc"] == "2026-12-28T06:31:00+00:00"


# Entries that could not be saved, and an app that is killed ----------------------------------

KILLED = """
import os, sqlite3, sys
sys.path[:0] = sys.argv[1:3]
import audit
from sessions import prepare_exit
connect, db, action, point = sqlite3.connect, *sys.argv[3:6]

class Killed(sqlite3.Connection):
    def execute(self, query, *values):
        if point == "before commit" and query == "COMMIT":
            os._exit(9)
        result = super().execute(query, *values)
        if point == "after commit" and query == "COMMIT":
            os._exit(9)
        return result

sqlite3.connect = lambda *a, **k: connect(*a, factory=Killed, **k)
prepare_exit("51F22029", db_path=db) if action == "quote" else audit.catch_up(db)
"""


def killed(db, action, point):
    result = subprocess.run([sys.executable, "-c", KILLED, str(HERE.parent), str(HERE), str(db), action, point],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 9, result.stderr[-800:]


@pytest.mark.parametrize("point,quoted", [("before commit", False), ("after commit", True)])
def test_quote_and_waiting_entry_are_saved_together_or_not_at_all(db, backdate, point, quoted):
    """The app is killed in the last moment before, and the first moment after, the quote is saved."""
    backdate(create_entry_session(PLATE, db)["ticket_token"], 2)
    break_history(db)
    killed(db, "quote", point)
    assert ticket(db) == (("payment_pending", 1000) if quoted else ("active", None))
    assert audit.waiting(db) == quoted and quotes(db) == []
    rows(db, "DROP TRIGGER broken")
    audit.catch_up(db)
    assert quotes(db) == ([(None, 1000)] if quoted else []) and audit.waiting(db) == 0


@pytest.mark.parametrize("point", ["before commit", "after commit"])
def test_entry_moves_from_the_outbox_exactly_once(db, hands, point):
    create_entry_session(PLATE, db)
    hands.passes(3600)
    break_history(db)
    leave(db, PLATE)
    rows(db, "DROP TRIGGER broken")
    killed(db, "catch up", point)
    assert (len(quotes(db)), audit.waiting(db)) == ((0, 1) if point == "before commit" else (1, 0))
    for _ in range(2):
        audit.catch_up(db)
    assert quotes(db) == [(None, 500)] and audit.waiting(db) == 0
    assert audit.history(db)[0]["occurred_at_utc"] == "2026-12-28T07:30:00+00:00"       # the time of the quote


def test_clock_jump_noticed_while_the_database_is_locked_survives_a_restart(db, hands, monkeypatch):
    monkeypatch.setattr(audit, "SHORT_WAIT_SECONDS", 0.1)
    create_entry_session(PLATE, db)
    hands.passes(60)
    hands.jump(7200)
    blocker = sqlite3.connect(db, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    for _ in range(3):
        audit.catch_up(db)
    blocker.execute("ROLLBACK")
    blocker.close()
    assert audit.waiting(db) == 1 and warnings(db) == []
    audit._handled.clear()                      # a new process remembers nothing
    with use_clock(Hands("2026-12-28 15:00:00").clock):
        create_entry_session("LATE0004", db)
        audit.catch_up(db)
    assert warnings(db) == [(PLATE, 7200.0)] and audit.waiting(db) == 0


@pytest.mark.parametrize("problem", ["damaged", "not a file"])
def test_payment_succeeds_when_history_and_outbox_both_fail(db, hands, problem):
    create_entry_session(PLATE, db)
    hands.passes(3600)
    break_history(db)
    if problem == "damaged":
        audit.outbox_path(db).write_bytes(b"this is not a database " * 100)
    else:
        audit.outbox_path(db).mkdir()
    leave(db, PLATE)
    assert ticket(db) == ("exited", 500) and audit.waiting(db) == 1     # in memory only
    rows(db, "DROP TRIGGER broken")
    audit.catch_up(db)
    assert quotes(db) == [(None, 500)] and audit.waiting(db) == 0


def test_no_outbox_file_is_made_while_everything_works(db, hands):
    create_entry_session(PLATE, db)
    hands.passes(60)
    hands.jump(3600)
    audit.catch_up(db)
    leave(db, PLATE)
    assert not audit.outbox_path(db).exists()


# Upgrade of older databases -----------------------------------------------------------------

@pytest.fixture
def old_db(tmp_path):
    """A database exactly as earlier versions created it, with records in every table."""
    path = tmp_path / "records" / "parking.db"
    path.parent.mkdir()
    connection = sqlite3.connect(path)
    connection.executescript((HERE / "legacy_schema.sql").read_text())
    connection.executescript("""
        INSERT INTO parking_sessions VALUES
            (1, 'T1', '51G51008', '2026-12-27T10:00:00+00:00', '2026-12-27T12:00:05+00:00', 'exited', 1000, '2026-12-27T10:00:00+00:00'),
            (2, 'T2', '51F22029', '2026-12-28T04:30:00+00:00', NULL, 'payment_pending', 500, '2026-12-28T04:30:00+00:00'),
            (3, 'T3', '51F78904', '2026-12-28T05:30:00+00:00', NULL, 'active', NULL, '2026-12-28T05:30:00+00:00');
        INSERT INTO payments VALUES (1, 1, 'SIM-A', 1000, 'confirmed', '2026-12-27T12:00:00+00:00'),
                                    (2, 2, 'SIM-B', 500, 'failed', '2026-12-28T05:35:00+00:00');
        INSERT INTO anpr_events VALUES (1, 'Entry', 'video', 'read', '51G51008', 0.9, '2026-12-27T10:00:00+00:00');
        INSERT INTO exit_events VALUES (1, 1, 'payment_confirmed', '2026-12-27T12:00:00+00:00'),
                                       (2, 1, 'barrier_opened', '2026-12-27T12:00:00+00:00');
        INSERT INTO exit_passage_evidence VALUES (1, 'a', '51G51008', 0.7, 'Toward bottom', 1, 2, '[]', '2026-12-27T12:00:05+00:00');
    """)
    connection.close()
    return path


def contents(path):
    """Every old table's definition and rows, in storage order."""
    return {table: (rows(path, "SELECT sql FROM sqlite_master WHERE name = ?", table),
                    rows(path, f"SELECT rowid, * FROM {table}")) for table in TABLES}


def backups(path):
    return sorted((path.parent / "backups").glob("*"))


def test_upgrade_adds_the_history_and_leaves_existing_records_alone(old_db):
    before = contents(old_db)
    assert all(before[table][1] for table in TABLES)
    backup = upgrade_database(old_db)
    assert contents(old_db) == before and contents(backup) == before
    assert rows(backup, "PRAGMA user_version") == [(0,)] and rows(old_db, "PRAGMA user_version") == [(1,)]
    assert audit.history(old_db) == []          # nothing is invented for old quotes
    assert rows(old_db, "PRAGMA integrity_check") == [("ok",)] and rows(old_db, "PRAGMA foreign_key_check") == []


def test_upgrade_runs_once(old_db):
    first = upgrade_database(old_db)
    after = old_db.read_bytes()
    assert [upgrade_database(old_db) for _ in range(3)] == [None] * 3
    initialize_database(old_db)
    assert old_db.read_bytes() == after and backups(old_db) == [first]


def test_upgraded_database_has_the_same_structure_as_a_new_one(old_db, db):
    upgrade_database(old_db)
    names = "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY 1, 2"
    assert rows(old_db, names) == rows(db, names)
    history = "SELECT sql FROM sqlite_master WHERE tbl_name = 'billing_audit' AND sql IS NOT NULL ORDER BY name"
    assert rows(old_db, history) == rows(db, history)


def test_open_session_continues_after_the_upgrade(old_db, hands):
    upgrade_database(old_db)
    hands.set("2026-12-28 12:30:00")            # 07:00 UTC, 2.5 hours after the entry
    leave(old_db, PLATE)
    assert quotes(old_db) == [(500, 1500)]      # the old quote is still known
    assert rows(old_db, "SELECT status, amount_cents FROM payments WHERE session_id = 2") == [
        ("failed", 500), ("confirmed", 1500)]


def test_parking_works_before_the_upgrade_and_history_follows(old_db, hands):
    """An upgrade that is not possible yet must not stop the parking lane."""
    hands.set("2026-12-28 12:30:00")
    leave(old_db, PLATE)
    assert ticket(old_db) == ("exited", 1500) and audit.waiting(old_db) == 1
    upgrade_database(old_db)
    audit.catch_up(old_db)
    assert quotes(old_db) == [(500, 1500)] and audit.waiting(old_db) == 0


@pytest.mark.parametrize("problem", ["backup", "table", "locked"])
def test_failed_upgrade_changes_nothing_and_can_be_repeated(old_db, monkeypatch, problem):
    import database

    before, blocker = old_db.read_bytes(), None
    with monkeypatch.context() as patch:
        if problem == "backup":
            (old_db.parent / "backups").write_text("a file is in the way")
        elif problem == "table":
            real = database._add_billing_history
            patch.setattr(database, "_add_billing_history", lambda c: (real(c), c.execute("SELECT * FROM missing")))
        else:
            connect = sqlite3.connect
            patch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.1}))
            blocker = connect(old_db, isolation_level=None)
            blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises((sqlite3.Error, OSError)):
            upgrade_database(old_db)
    if blocker:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert old_db.read_bytes() == before
    if problem == "backup":
        (old_db.parent / "backups").unlink()
    assert backups(old_db) == []                # no useless or half-finished backup is left
    assert upgrade_database(old_db) in backups(old_db) and len(backups(old_db)) == 1


KILLED_UPGRADE = """
import os, sys
sys.path.insert(0, sys.argv[1])
import database
add = database._add_billing_history
database._add_billing_history = lambda connection: (add(connection), os._exit(9))
database.upgrade_database(sys.argv[2])
"""


def test_upgrade_killed_halfway_is_undone_and_completed_next_time(old_db):
    before = contents(old_db)
    killed = subprocess.run([sys.executable, "-c", KILLED_UPGRADE, str(HERE.parent), str(old_db)], timeout=60)
    assert killed.returncode == 9
    assert contents(old_db) == before and rows(old_db, "PRAGMA user_version") == [(0,)]
    assert upgrade_database(old_db) and contents(old_db) == before and audit.history(old_db) == []


def test_two_programs_upgrading_at_once_make_one_backup(old_db):
    before, made = contents(old_db), []
    assert together(5, lambda: made.append(upgrade_database(old_db))) == []
    assert sum(path is not None for path in made) == 1 and len(backups(old_db)) == 1
    assert contents(old_db) == before
