import sqlite3
import threading

import pytest

from billing import calculate_fee
from conftest import crossing
from database import create_entry_session, find_open_session, list_open_sessions, send_to_review
from exit_workflow import start_simulated_exit
from lane_controller import LaneController
from reports import get_dashboard_data
from sessions import prepare_exit

DIGEST = "a" * 64


def status(db, token):
    with sqlite3.connect(db) as connection:
        return connection.execute("SELECT status, exit_time_utc FROM parking_sessions WHERE ticket_token = ?",
                                  (token,)).fetchone()


def events(vehicle, plate, evidence_plate=None):
    return [
        {"id": f"lock-{vehicle}", "type": "plate_locked", "vehicle": vehicle, "plate": plate, "confidence": 0.95},
        {"id": f"pay-{vehicle}", "type": "payment_due", "vehicle": vehicle, "plate": plate},
        {"id": f"pass-{vehicle}", "type": "vehicle_passed", "vehicle": vehicle, "plate": plate,
         "evidence": crossing(evidence_plate or plate)},
    ]


@pytest.mark.parametrize("minutes,fee", [(0, 0), (10, 0), (11, 500), (70, 500), (71, 1000)])
def test_started_intervals_are_charged_after_free_time(minutes, fee):
    assert calculate_fee(minutes, 10, 60, 500) == fee


def test_second_entry_is_refused_while_a_session_is_open(db):
    create_entry_session("51G51008", db)
    with pytest.raises(ValueError, match="open parking session"):
        create_entry_session("51g-51008", db)
    prepare_exit("51G51008", db_path=db)
    with pytest.raises(ValueError, match="open parking session"):
        create_entry_session("51G51008", db)


def test_reentry_after_an_unseen_exit_sends_the_paid_session_to_review(db):
    first = create_entry_session("S243LBW", db)
    prepare_exit("S243LBW", db_path=db)
    start_simulated_exit(first["ticket_token"], db_path=db)
    second = create_entry_session("S243LBW", db)
    assert status(db, first["ticket_token"])[0] == "review_required"
    assert [s["id"] for s in list_open_sessions(db)] == [second["id"]]


def test_exit_can_be_prepared_again_while_payment_is_pending(db, backdate):
    token = create_entry_session("GP03EZX", db)["ticket_token"]
    backdate(token, 2)
    first = prepare_exit("GP03EZX", db_path=db)
    again = prepare_exit("GP03EZX", db_path=db)
    assert first["fee_cents"] == again["fee_cents"] == 1000
    assert again["ticket_token"] == token


def test_paid_ticket_is_never_charged_twice(db, backdate):
    token = create_entry_session("GP03EZX", db)["ticket_token"]
    backdate(token, 2)
    prepare_exit("GP03EZX", db_path=db)
    start_simulated_exit(token, db_path=db)
    assert prepare_exit("GP03EZX", db_path=db)["status"] == "paid"
    start_simulated_exit(token, db_path=db)
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 1


def test_lookalike_read_matches_only_when_unambiguous(db):
    create_entry_session("S243LBW", db)
    assert find_open_session("5243LBW", db)["plate_text"] == "S243LBW"
    assert find_open_session("S244LBW", db) is None
    create_entry_session("SZ43LBW", db)
    assert find_open_session("5243LBW", db) is None          # two candidates: do not guess
    assert find_open_session("S243LBW", db)["plate_text"] == "S243LBW"


def test_exit_events_quote_pay_and_record_the_passage(db, backdate):
    token = create_entry_session("S243LBW", db)["ticket_token"]
    backdate(token, 3)
    lane = LaneController("Exit", DIGEST, db_path=db)
    lock, pay, leave = events("v1", "5243LBW")
    assert "read as 5243LBW" in lane.apply(lock).text
    assert status(db, token)[0] == "payment_pending"
    assert lane.apply(pay).level == "success"
    assert lane.apply(leave).level == "success"
    assert status(db, token)[0] == "exited" and status(db, token)[1]
    data = get_dashboard_data(db)
    assert (data["inside_count"], data["exited_count"], data["revenue_minor_units"]) == (0, 1, 1500)


def test_events_are_applied_once(db):
    lane = LaneController("Entry", DIGEST, db_path=db)
    event = events("v1", "51F22029")[0]
    assert lane.apply(event).level == "success"
    assert lane.apply(event) is None
    assert len(list_open_sessions(db)) == 1


def test_leaving_unpaid_is_flagged_and_not_counted_as_revenue(db, backdate):
    token = create_entry_session("51F22029", db)["ticket_token"]
    backdate(token, 1)
    lane = LaneController("Exit", DIGEST, approve_payments=False, db_path=db)
    levels = [lane.apply(event).level for event in events("v1", "51F22029")]
    assert levels == ["info", "warning", "error"]
    assert status(db, token)[0] == "review_required"
    data = get_dashboard_data(db)
    assert (data["exited_count"], data["revenue_minor_units"]) == (1, 0)


def test_missed_passage_keeps_the_ticket_open_and_gives_advice(db):
    token = create_entry_session("51F22029", db)["ticket_token"]
    lane = LaneController("Exit", DIGEST, db_path=db)
    for event in events("v1", "51F22029")[:2]:
        lane.apply(event)
    notice = lane.apply({"id": "miss-v1", "type": "passage_missed", "vehicle": "v1", "plate": "51F22029",
                         "suggested_line": 0.67})
    assert "about 67%" in notice.text and status(db, token)[0] == "paid"


def test_several_vehicles_keep_separate_tickets(db):
    plates = ["51G51008", "51F22029", "51F78904"]
    entry = LaneController("Entry", DIGEST, db_path=db)
    for i, plate in enumerate(plates):
        entry.apply(events(f"v{i}", plate)[0])
    leaving = LaneController("Exit", DIGEST, db_path=db)
    for i, plate in enumerate(plates):
        for event in events(f"v{i}", plate):
            leaving.apply(event)
    assert get_dashboard_data(db)["exited_count"] == 3


def test_unknown_vehicle_and_stuck_session(db):
    lane = LaneController("Exit", DIGEST, db_path=db)
    assert [getattr(lane.apply(e), "level", None) for e in events("v1", "NOBODY1")] == ["warning", None, None]
    token = create_entry_session("51F22029", db)["ticket_token"]
    send_to_review(token, db)
    with pytest.raises(ValueError):
        send_to_review(token, db)


def together(count, action):
    """Run the same action in several threads at the same moment."""
    gate, errors = threading.Barrier(count), []

    def run():
        gate.wait()
        try:
            action()
        except ValueError as error:
            errors.append(str(error))

    threads = [threading.Thread(target=run) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return errors


def test_lanes_acting_at_the_same_moment_cannot_duplicate_a_session_or_a_charge(db, backdate):
    for i in range(8):
        plate = f"RACE{i:03d}"
        assert len(together(5, lambda: create_entry_session(plate, db))) == 4
        token = find_open_session(plate, db)["ticket_token"]
        backdate(token, 2)
        prepare_exit(plate, db_path=db)
        together(4, lambda: start_simulated_exit(token, db_path=db))
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM parking_sessions").fetchone()[0] == 8
        assert connection.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 8


def test_misread_plate_does_not_open_a_second_session(db):
    lane = LaneController("Entry", DIGEST, db_path=db)
    lane.apply(events("v1", "S243LBW")[0])
    assert "looks like S243LBW" in lane.apply(events("v2", "5243LBW")[0]).text
    assert [s["plate_text"] for s in list_open_sessions(db)] == ["S243LBW"]
    assert find_open_session("5Z43LBW", db)["plate_text"] == "S243LBW"      # still able to leave
