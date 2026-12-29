"""Which moment decides a fee, what may replace a quote, and what survives failures."""

import sqlite3
import subprocess
import sys

import pytest

from clock import use_clock
from database import create_entry_session, find_open_session, write_transaction
from exit_workflow import start_simulated_exit
from lane_controller import LaneController
from reports import get_dashboard_data
from sessions import prepare_exit
from test_parking_records import together
from test_timestamps import DIGEST, Hands, lane_events, rows
from ui.panel import panel_html
from ui.state import ParkingState

PLATE = "51F22029"


@pytest.fixture
def hands():
    moved = Hands()                     # 12:00:00 in India is 06:30:00 UTC
    with use_clock(moved.clock):
        yield moved


def exit_lane(db, approve=True, digest=DIGEST):
    return LaneController("Exit", digest, approve_payments=approve, db_path=db)


def ticket(db, plate=PLATE):
    return rows(db, "SELECT status, fee_cents FROM parking_sessions WHERE plate_text = ?", plate)[0]


def unpaid(db, hands, plate=PLATE):
    """A car that was quoted Rs 5 and whose payment was declined."""
    create_entry_session(plate, db)
    hands.passes(3600)
    lane = exit_lane(db, approve=False)
    for event in lane_events(plate)[:2]:
        lane.apply(event)
    assert ticket(db, plate) == ("payment_pending", 500)
    return lane


# 1 and 2: four moments, one of which decides the fee ---------------------------

def test_only_the_quote_time_decides_the_billed_stay(db, hands):
    create_entry_session(PLATE, db)
    lane = exit_lane(db)
    recognized, payment, crossed = lane_events(PLATE)
    hands.passes(70 * 60)
    lane.apply(recognized)              # read and quoted after 70 min: Rs 5
    hands.passes(10 * 60)
    lane.apply(payment)                 # 80 min would cost Rs 10
    hands.passes(90 * 60)
    lane.apply(crossed)                 # 170 min would cost Rs 15
    quote = lane.tickets["v"]
    assert quote["quoted_at_utc"] == "2026-12-28T07:40:00+00:00"
    assert rows(db, "SELECT created_at_utc FROM anpr_events") == [("2026-12-28T07:40:00+00:00",)]
    assert rows(db, "SELECT created_at_utc, amount_cents FROM payments") == [("2026-12-28T07:50:00+00:00", 500)]
    assert rows(db, "SELECT exit_time_utc, fee_cents FROM parking_sessions") == [("2026-12-28T09:20:00+00:00", 500)]


# 3: retries -------------------------------------------------------------------

def test_retry_charges_the_original_quote_once(db, hands):
    lane = unpaid(db, hands)
    token = lane.current_token
    hands.passes(5 * 3600)              # a new quote would now cost Rs 30
    lane.approve_payments = True
    retry = {"ticket_token": token, "plate_text": PLATE}
    assert "paid Rs 5." in lane.pay(retry).text
    together(5, lambda: lane.pay(retry))
    assert rows(db, "SELECT status, amount_cents FROM payments") == [("failed", 500), ("confirmed", 500)]


# 4: what can replace an unpaid quote ---------------------------------------------

@pytest.mark.parametrize("name", ["same event", "another vehicle", "unreadable vehicle", "entry lane", "declined again"])
def test_unpaid_quote_is_not_replaced_by(db, hands, name):
    lane = unpaid(db, hands)
    create_entry_session("OTHER222", db)
    hands.passes(7200)
    recognized, payment, _ = lane_events(PLATE)
    {"same event": lambda: lane.apply(recognized),
     "another vehicle": lambda: exit_lane(db).apply(lane_events("OTHER222")[0]),
     "unreadable vehicle": lambda: exit_lane(db).apply({"id": "n", "type": "no_read", "vehicle": None, "plate": ""}),
     "entry lane": lambda: LaneController("Entry", DIGEST, db_path=db).apply(recognized),
     "declined again": lambda: lane.pay(lane.tickets["v"])}[name]()
    assert ticket(db) == ("payment_pending", 500)


@pytest.mark.parametrize("read", [PLATE, "S1F22029"])       # exact, and one look-alike character off
def test_new_recognition_refreshes_the_quote_and_says_so(db, hands, read):
    """The confirmed rule: reading the plate again before payment refreshes the fee."""
    unpaid(db, hands)
    hands.passes(7200)
    notice = exit_lane(db).apply(lane_events(read)[0])
    assert ticket(db) == ("payment_pending", 1500)
    assert "Fee updated from Rs 5 to Rs 15." in notice.text


def test_paid_quote_is_never_replaced(db, hands):
    lane = unpaid(db, hands)
    lane.approve_payments = True
    lane.pay(lane.tickets["v"])
    hands.passes(7200)
    exit_lane(db).apply(lane_events(PLATE)[0])
    assert ticket(db) == ("paid", 500)


# 5: clock warning ------------------------------------------------------------------

def test_clock_warning_stays_visible_and_belongs_to_its_ticket(db, hands):
    state = ParkingState(lane=exit_lane(db))
    create_entry_session(PLATE, db)
    hands.passes(1800)
    hands.jump(7200)
    hands.passes(1)
    create_entry_session("51G51008", db)
    for event in lane_events(PLATE):
        state.notify(state.lane.apply(event))
        assert "CHECK FEE" in state.toast["text"] and PLATE in state.toast["text"]
        assert state.toast["level"] == "warning"
    warned = [notice.text for _, notice in state.log if notice.level == "warning"]
    assert len(warned) == 2 and all(PLATE in text for text in warned) and "PK-00001" in warned[-1]

    def receipt():
        token = state.lane.current_token
        data = get_dashboard_data(db, ticket_token=token)
        return panel_html(data, data["latest_session"], "Exit", True, state.lane.clock_warning(token))

    assert "Check the fee" in receipt()
    state.notify(state.lane.apply(lane_events("51G51008", vehicle="w")[0]))     # arrived after the jump
    assert "51G51008" in receipt() and "Check the fee" not in receipt()


# 6: unusable times -------------------------------------------------------------------

@pytest.mark.parametrize("value", ["", "yesterday", "2026-12-28T09:00:00", "2026-12-28 09:00",
                                   "2999-01-01T00:00:00+00:00"])
def test_unusable_entry_time_cannot_be_charged_in_any_way(db, value):
    token = create_entry_session(PLATE, db)["ticket_token"]
    rows(db, "UPDATE parking_sessions SET entry_time_utc = ?", value)
    assert exit_lane(db).apply(lane_events(PLATE)[0]).level == "warning"
    for charge in (lambda: prepare_exit(PLATE, db_path=db), lambda: start_simulated_exit(token, db_path=db)):
        with pytest.raises(ValueError):
            charge()
    assert ticket(db) == ("active", None) and rows(db, "SELECT COUNT(*) FROM payments") == [(0,)]


# 7: transactions and locks -------------------------------------------------------------

KILL = """
import os, sqlite3, sys
sys.path.insert(0, sys.argv[1])
import exit_workflow
connect, point = sqlite3.connect, sys.argv[4]

class Killed(sqlite3.Connection):
    def execute(self, query, *values):
        result = super().execute(query, *values)
        if point in query or point in str(values):
            os._exit(9)
        return result

sqlite3.connect = lambda *a, **k: connect(*a, factory=Killed, **k)
exit_workflow.start_simulated_exit(sys.argv[3], db_path=sys.argv[2])
"""


@pytest.mark.parametrize("point,payments", [
    ("INSERT INTO payments", 0), ("SET status = 'paid'", 0), ("payment_confirmed", 1)])
def test_killed_payment_is_all_or_nothing_and_can_be_repeated(db, backdate, point, payments):
    from config import PROJECT_DIR

    token = create_entry_session(PLATE, db)["ticket_token"]
    backdate(token, 2)
    prepare_exit(PLATE, db_path=db)
    killed = subprocess.run([sys.executable, "-c", KILL, str(PROJECT_DIR), str(db), token, point], timeout=60)
    assert killed.returncode == 9
    assert rows(db, "SELECT COUNT(*) FROM payments") == [(payments,)]
    assert ticket(db)[0] == ("paid" if payments else "payment_pending")
    assert start_simulated_exit(token, db_path=db)["status"] == "barrier_open"
    assert rows(db, "SELECT status, amount_cents FROM payments") == [("confirmed", 1000)]


class FinishedRun:
    def __init__(self, events):
        self.events = {event["id"]: {**event, "time": i} for i, event in enumerate(events)}

    def event(self, event_id):
        return self.events.get(event_id)


def test_payment_is_not_lost_when_the_database_is_busy(db, hands, monkeypatch):
    """An event that could not be saved stays open, and later ones wait for it."""
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.1}))
    create_entry_session(PLATE, db)
    hands.passes(3600)
    run = FinishedRun(lane_events(PLATE))
    state, ids = ParkingState(run=run, lane=exit_lane(db)), list(run.events)
    blocker = connect(db, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    for _ in range(3):
        state.apply(ids)                # the player repeats unsaved events
    assert state.lane.applied == set()
    assert [n.text for _, n in state.log] == [f"{PLATE}: the parking record could not be saved (database is locked). "
                                              "Trying again."]
    blocker.execute("ROLLBACK")
    blocker.close()
    state.apply(ids)
    assert state.lane.applied == set(ids) and ticket(db) == ("exited", 500)
    assert rows(db, "SELECT COUNT(*) FROM payments") == rows(db, "SELECT COUNT(*) FROM anpr_events") == [(1,)]


def test_read_is_logged_once_when_only_the_quote_had_to_be_repeated(db, hands, monkeypatch):
    """The database becomes busy after the read is logged and before the quote is saved."""
    import lane_controller

    create_entry_session(PLATE, db)
    hands.passes(3600)
    quote, busy = lane_controller.prepare_exit, [True, True]

    def sometimes_busy(*values, **options):
        if busy:
            busy.pop()
            raise sqlite3.OperationalError("database is locked")
        return quote(*values, **options)

    monkeypatch.setattr(lane_controller, "prepare_exit", sometimes_busy)
    run = FinishedRun(lane_events(PLATE))
    state = ParkingState(run=run, lane=exit_lane(db))
    for _ in range(3):
        state.apply(list(run.events))
    assert ticket(db) == ("exited", 500)
    assert rows(db, "SELECT COUNT(*) FROM anpr_events") == [(1,)]


def test_quote_payment_and_exit_race_charges_the_shown_amount_once(db, backdate):
    for i in range(6):
        plate, shown = f"RACE{i:04d}", []
        token = create_entry_session(plate, db)["ticket_token"]
        backdate(token, 1 + i)
        prepare_exit(plate, db_path=db)
        jobs = iter([lambda: prepare_exit(plate, db_path=db)] * 3
                    + [lambda: shown.append(start_simulated_exit(token, db_path=db)["amount_cents"])] * 4)
        together(7, lambda: next(jobs)())
        paid = rows(db, "SELECT p.amount_cents, s.fee_cents, s.status FROM payments p JOIN parking_sessions s "
                        "ON s.id = p.session_id WHERE s.ticket_token = ?", token)
        assert len(paid) == 1 and paid[0][0] == paid[0][1] and paid[0][2] == "paid"
        assert shown and set(shown) == {paid[0][0]}


def test_failed_transaction_leaves_nothing_behind(db):
    with pytest.raises(RuntimeError):
        with write_transaction(db) as connection:
            connection.execute("INSERT INTO parking_sessions (ticket_token, plate_text, entry_time_utc, created_at_utc) "
                               "VALUES ('T', ?, 'x', 'x')", (PLATE,))
            raise RuntimeError
    assert find_open_session(PLATE, db) is None
