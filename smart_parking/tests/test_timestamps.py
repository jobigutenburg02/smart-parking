"""Timekeeping and billing under controlled clocks. No test waits for real time to pass."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

import pytest

from billing import calculate_session_fee
from clock import Clock, parse_utc, timestamp, use_clock, utc_now
from conftest import crossing
from database import create_entry_session, list_open_sessions
from exit_workflow import start_simulated_exit
from lane_controller import LaneController
from reports import get_dashboard_data
from sessions import prepare_exit
from test_parking_records import together
from ui.clock import DISPLAY_ZONE, local
from ui.panel import _duration, panel_html
from ui.state import ParkingState

INDIA = ZoneInfo("Asia/Kolkata")
DIGEST = "a" * 64


class Hands:
    """The system's clocks, moved by hand."""

    def __init__(self, text="2026-12-28 12:00:00", monotonic=1_000.0):
        """Start at a time given in India."""
        self.wall = datetime.fromisoformat(text).replace(tzinfo=INDIA).timestamp()
        self.monotonic, self.raw = monotonic, 5_000.0
        self.clock = Clock(lambda: round(self.wall * 1e9), lambda: round(self.monotonic * 1e9),
                           lambda: round(self.raw * 1e9))

    def set(self, text):
        """Let real time pass until this time in India."""
        self.passes(datetime.fromisoformat(text).replace(tzinfo=INDIA).timestamp() - self.wall)

    def passes(self, seconds, speed=1.0):
        """Let real time pass. With speed 0.93 the kernel runs its clocks 7% slow."""
        self.wall += seconds * speed
        self.monotonic += seconds * speed
        self.raw += seconds

    def jump(self, seconds):
        """Change the system time without any time passing."""
        self.wall += seconds


@pytest.fixture
def hands():
    moved = Hands()
    with use_clock(moved.clock):
        yield moved


def lane_events(plate, vehicle="v", run=""):
    return [{"id": f"{run}lock-{vehicle}", "type": "plate_locked", "vehicle": vehicle, "plate": plate, "confidence": 0.9},
            {"id": f"{run}pay-{vehicle}", "type": "payment_due", "vehicle": vehicle, "plate": plate},
            {"id": f"{run}pass-{vehicle}", "type": "vehicle_passed", "vehicle": vehicle, "plate": plate,
             "evidence": crossing(plate)}]


def leave(db, plate, digest=DIGEST):
    """Send a vehicle through the exit lane and return its lane."""
    lane = LaneController("Exit", digest, db_path=db)
    for event in lane_events(plate):
        lane.apply(event)
    return lane


def rows(db, query, *values):
    connection = sqlite3.connect(db)
    try:
        with connection:
            return connection.execute(query, values).fetchall()
    finally:
        connection.close()


# Billing with real calendar times ------------------------------------------

@pytest.mark.parametrize("entry,leaving,duration,fee", [
    ("2026-12-28 23:58:00", "2026-12-29 00:12:00", "14m 00s", 500),       # 14 min, 4 charged
    ("2026-12-28 23:55:00", "2026-12-29 00:05:00", "10m 00s", 0),         # exactly the free time
    ("2026-12-28 22:00:00", "2026-12-29 09:30:00", "11h 30m", 6000),      # overnight
    ("2026-12-31 23:40:00", "2027-01-01 00:55:00", "1h 15m", 1000),       # New Year
    ("2028-02-28 23:00:00", "2028-03-01 01:00:00", "26h 0m", 13000),      # leap day in between
    ("2026-12-28 08:00:00", "2026-12-31 12:00:00", "76h 0m", 38000),      # more than three days
    ("2026-11-01 00:00:00", "2026-12-31 00:00:00", "1440h 0m", 720000),   # two months
])
def test_stays_across_midnight_and_over_many_days(db, hands, entry, leaving, duration, fee):
    hands.set(entry)
    create_entry_session("51F22029", db)
    hands.set(leaving)
    lane = leave(db, "51F22029")
    data = get_dashboard_data(db, ticket_token=lane.current_token)
    session = data["latest_session"]
    assert (session["status"], session["fee_cents"], data["revenue_minor_units"]) == ("exited", fee, fee)
    html = panel_html(data, session, "Exit", True)
    assert entry in html and leaving in html and f"<dd>{duration}</dd>" in html


@pytest.mark.parametrize("seconds,fee", [
    (0, 0), (600, 0), (601, 500), (4200, 500), (4201, 1000), (7800, 1000), (7801, 1500),
])
def test_existing_price_policy_is_unchanged(seconds, fee):
    """10 free minutes, started minutes rounded up, then Rs 5 for each started hour."""
    start = datetime(2026, 12, 28, 18, 25, tzinfo=timezone.utc)
    end = start + timedelta(seconds=seconds)
    assert calculate_session_fee(start.isoformat(), end.isoformat(), 10, 60, 500) == fee


def test_daylight_saving_elsewhere_does_not_change_a_fee():
    new_york = ZoneInfo("America/New_York")
    entry, leaving = (datetime(2026, 11, 1, hour, 30, tzinfo=new_york).isoformat() for hour in (0, 2))
    assert calculate_session_fee(entry, leaving, 10, 60, 500) == 1500      # three real hours


# Restarts -------------------------------------------------------------------

STEP = """
import json, sys
sys.path[:0] = sys.argv[1:3]
from clock import Clock, use_clock
wall, monotonic = float(sys.argv[4]), float(sys.argv[5])
with use_clock(Clock(lambda: round(wall * 1e9), lambda: round(monotonic * 1e9), lambda: round(monotonic * 1e9))):
    if sys.argv[6] == "enter":
        from database import create_entry_session
        create_entry_session("51F22029", sys.argv[3])
    else:
        from sessions import prepare_exit
        quote = prepare_exit("51F22029", db_path=sys.argv[3])
        print(json.dumps([quote["fee_cents"], quote["entry_time_utc"], quote["quoted_at_utc"], quote["clock_warning"]]))
"""


def test_restarting_the_app_does_not_change_the_stay(db, tmp_path):
    """Entry and exit run in separate Python processes, as after a real restart."""
    def process(moment, monotonic, action):
        wall = datetime.fromisoformat(moment).replace(tzinfo=INDIA).timestamp()
        root = Path(__file__).resolve().parent
        result = subprocess.run([sys.executable, "-c", STEP, str(root.parent), str(root), str(db), str(wall),
                                 str(monotonic), action], capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr[-500:]
        return json.loads(result.stdout) if result.stdout else None

    process("2026-12-28 23:58:00", 90_000.0, "enter")
    # The second process has a much lower monotonic clock, as after a reboot.
    fee, entry, quoted, warning = process("2026-12-29 02:30:00", 12.0, "exit")
    assert (fee, warning) == (1500, None)       # 152 min, 142 charged
    assert parse_utc(quoted) - parse_utc(entry) == timedelta(hours=2, minutes=32)


# Clock faults ----------------------------------------------------------------

def test_wsl_clock_that_runs_slow_and_jumps_forward(hands, db):
    """The fault measured on 28 December: 7% slow, stepped by about 2.4 s every 34 s."""
    truth, worst, stamps = 0, 0.0, {}
    mark = hands.clock.mark()
    for step in range(1, 400):
        hands.passes(17, speed=0.93)
        if step % 2 == 0:
            hands.jump(34 * 0.07)
        truth += 17
        stamps[truth] = utc_now()
        if truth - 1700 in stamps:
            worst = max(worst, abs((stamps[truth] - stamps[truth - 1700]).total_seconds() - 1700))
    assert worst < 2.5                                      # errors do not add up
    assert hands.clock.changes() == []                      # and are not reported as a changed clock
    assert hands.clock.timer_error(mark) == pytest.approx(-7.0, abs=0.1)


def test_exit_is_never_stamped_before_the_entry_after_a_small_correction(hands, db):
    entry = create_entry_session("51F22029", db)["entry_time_utc"]
    hands.jump(-3)
    quote = prepare_exit("51F22029", db_path=db)
    assert quote["quoted_at_utc"] >= entry and quote["fee_cents"] == 0
    hands.passes(10)
    assert utc_now().timestamp() == pytest.approx(hands.wall, abs=0.001)    # caught up again


def test_large_clock_change_is_followed_and_the_fee_is_flagged(hands, db):
    """After sleep, WSL may be hours behind. A car enters, then the time is corrected."""
    hands.jump(-4 * 3600)
    create_entry_session("51F22029", db)
    hands.passes(300)
    hands.jump(4 * 3600)
    quote = prepare_exit("51F22029", db_path=db)
    assert quote["fee_cents"] == 2000                       # policy: stored times decide the fee
    assert "about 240 min" in quote["clock_warning"]
    notice = LaneController("Exit", DIGEST, db_path=db).apply(lane_events("51F22029")[0])
    assert notice.level == "warning" and "Check the fee" in notice.text
    # A vehicle that arrives afterwards is not affected.
    hands.passes(60)
    create_entry_session("51G51008", db)
    hands.passes(1200)
    assert prepare_exit("51G51008", db_path=db)["clock_warning"] is None


def test_clock_set_back_by_hours_is_refused_not_billed(hands, db):
    create_entry_session("51F22029", db)
    hands.passes(1800)
    hands.jump(-3 * 3600)
    with pytest.raises(ValueError, match="before entry"):
        prepare_exit("51F22029", db_path=db)
    assert [s["status"] for s in list_open_sessions(db)] == ["active"]      # nothing was changed


def test_changing_the_clock_during_inference_does_not_disturb_it(tmp_path):
    from test_pipeline import detect, make_video, plates, run_for, wait

    shift = [0.0]
    clip = make_video(tmp_path / "two.mp4")
    with use_clock(Clock(wall_ns=lambda: time.time_ns() + round(shift[0] * 1e9))):
        seen = []

        def shifting(*values):
            seen.append(1)
            shift[0] = {8: 2.4, 16: -3600.0, 24: 7200.0}.get(len(seen), shift[0])
            return detect(*values)

        run = run_for(clip, detect=shifting)
        started = time.monotonic()
        run.start()
        assert wait(lambda: run.state == "completed")
        took = time.monotonic() - started
        summary = run.metrics.summary()
    assert plates(run) == ["AAA1111", "BBB2222"] and len(seen) > 24
    assert 0 < summary["elapsed_s"] <= took + 0.1 and summary["dropped"] == 0
    assert all(0 <= row[4] < 5000 for row in run.metrics.rows())


def test_timer_fault_is_reported_with_the_measurements(hands):
    from pipeline.metrics import InferenceMetrics

    metrics = InferenceMetrics()
    metrics.begin()
    metrics.add_frame(0, 1, [], 1, 1)
    assert metrics.summary()["timer_error_percent"] is None         # too early to tell
    hands.passes(20, speed=0.93)
    metrics.end()
    hands.passes(20)
    assert metrics.summary()["timer_error_percent"] == pytest.approx(-7.0, abs=0.01)
    assert metrics.summary()["elapsed_s"] == pytest.approx(18.6)


@pytest.mark.parametrize("jump", [4 * 3600, -4 * 3600, 90, -90])
def test_only_stays_that_span_a_clock_change_are_flagged(hands, jump):
    from clock import changes

    def changes_during(start):
        return [change for change in changes() if change.affects(start)]

    def stamp():
        return parse_utc(timestamp())

    long_before = stamp()
    hands.passes(900)
    just_before = stamp()
    hands.passes(0.4)
    hands.jump(jump)
    noticed = stamp()                   # this vehicle arrives as the jump is noticed
    assert len(changes_during(long_before)) == len(changes_during(just_before)) == 1
    assert changes_during(noticed) == []
    if jump > 0:                        # after a step back, times repeat and stay under suspicion
        hands.passes(1)
        assert changes_during(stamp()) == []


# Repeats and simultaneous lanes ----------------------------------------------

def test_duplicate_exit_events_and_clips_charge_once(db, hands):
    create_entry_session("51F22029", db)
    hands.passes(2 * 3600)
    lane = LaneController("Exit", DIGEST, db_path=db)
    for event in lane_events("51F22029") * 3:                       # the same events again
        lane.apply(event)
    for event in lane_events("51F22029", run="again-"):             # new events in the same run
        lane.apply(event)
    left = rows(db, "SELECT exit_time_utc FROM parking_sessions")
    hands.passes(600)
    leave(db, "51F22029")                                           # the same clip again
    leave(db, "51F22029", "b" * 64)                                 # another clip of the exit
    assert rows(db, "SELECT status, amount_cents FROM payments") == [("confirmed", 1000)]
    assert rows(db, "SELECT exit_time_utc FROM parking_sessions") == left
    assert rows(db, "SELECT COUNT(*) FROM exit_events") == [(3,)]


def test_repeated_payment_requests_charge_once(db, hands):
    token = create_entry_session("51F22029", db)["ticket_token"]
    hands.passes(3 * 3600)
    prepare_exit("51F22029", db_path=db)
    declined = [start_simulated_exit(token, False, db)["status"] for _ in range(2)]
    refused = together(6, lambda: start_simulated_exit(token, db_path=db))      # six first payments at once
    assert declined == ["payment_failed"] * 2 and len(refused) <= 5
    repeated = [start_simulated_exit(token, db_path=db) for _ in range(3)]
    assert {(r["status"], r["amount_cents"]) for r in repeated} == {("barrier_open", 1500)}
    hands.passes(3600)
    again = prepare_exit("51F22029", db_path=db)                    # asked again after paying
    assert (again["status"], again["fee_cents"]) == ("paid", 1500)
    assert rows(db, "SELECT COUNT(*), SUM(amount_cents) FROM payments WHERE status = 'confirmed'") == [(1, 1500)]


def test_message_shows_the_amount_that_was_recorded(db, hands, monkeypatch):
    """Another lane refreshes the quote just before this lane takes the payment."""
    import exit_workflow

    token = create_entry_session("51F22029", db)["ticket_token"]
    hands.passes(3600)
    assert prepare_exit("51F22029", db_path=db)["fee_cents"] == 500
    pay = exit_workflow.simulate_payment

    def refreshed_first(*values, **options):
        hands.passes(2 * 3600)
        prepare_exit("51F22029", db_path=db)
        return pay(*values, **options)

    monkeypatch.setattr(exit_workflow, "simulate_payment", refreshed_first)
    assert start_simulated_exit(token, db_path=db)["amount_cents"] == 1500
    assert rows(db, "SELECT amount_cents FROM payments") == [(1500,)]


def test_vehicles_leaving_and_arriving_together_are_not_mixed_up(db, hands):
    leaving = {f"OUT{i:04d}": i for i in range(1, 9)}               # hours parked
    for plate, hours in sorted(leaving.items(), key=lambda item: -item[1]):
        hands.set(f"2026-12-30 {12 - hours:02d}:00:00")
        create_entry_session(plate, db)
    hands.set("2026-12-30 12:00:00")
    jobs = [lambda plate=plate: leave(db, plate) for plate in leaving]
    jobs += [lambda i=i: create_entry_session(f"IN{i:05d}", db) for i in range(8)]
    pending = iter(jobs)
    assert together(len(jobs), lambda: next(pending)()) == []
    fees = dict(rows(db, "SELECT plate_text, fee_cents FROM parking_sessions WHERE status = 'exited'"))
    assert fees == {plate: hours * 500 for plate, hours in leaving.items()}
    assert dict(rows(db, "SELECT s.plate_text, p.amount_cents FROM payments p JOIN parking_sessions s "
                         "ON s.id = p.session_id")) == fees
    assert sorted(s["plate_text"] for s in list_open_sessions(db)) == [f"IN{i:05d}" for i in range(8)]


def test_returning_vehicle_gets_a_new_session_each_time(db, hands):
    for hours in (1, 2, 3):
        create_entry_session("51F22029", db)
        hands.passes(hours * 3600)
        leave(db, "51F22029", f"{hours}" * 64)
        hands.passes(1800)
    assert rows(db, "SELECT id, status, fee_cents FROM parking_sessions") == [
        (1, "exited", 500), (2, "exited", 1000), (3, "exited", 1500)]
    assert len({token for (token,) in rows(db, "SELECT ticket_token FROM parking_sessions")}) == 3


# Stored and shown times --------------------------------------------------------

BAD_TIMES = [None, "", "   ", "yesterday", "2026-12-28", "2026-12-28T09:00:00", "2026-13-45T99:00:00+00:00",
             1766912400, "0001-01-01T00:00:00+14:00"]


@pytest.mark.parametrize("value", BAD_TIMES)
def test_missing_or_malformed_times_are_refused(value):
    good = "2026-12-28T10:00:00+00:00"
    for entry, leaving in ((value, good), (good, value)):
        with pytest.raises(ValueError):
            calculate_session_fee(entry, leaving, 10, 60, 500)
    assert local(value) is None


@pytest.mark.parametrize("value", ["", "yesterday", "2026-12-28T09:00:00"])
def test_one_bad_record_neither_breaks_the_page_nor_gets_a_fee(db, hands, value):
    bad = create_entry_session("BADTIME1", db)
    create_entry_session("GOOD0002", db)
    rows(db, "UPDATE parking_sessions SET entry_time_utc = ? WHERE id = ?", value, bad["id"])
    notice = LaneController("Exit", DIGEST, db_path=db).apply(lane_events("BADTIME1")[0])
    assert notice.level == "warning" and "recorded time" in notice.text
    assert rows(db, "SELECT status, fee_cents FROM parking_sessions WHERE id = ?", bad["id"]) == [("active", None)]
    data = get_dashboard_data(db, ticket_token=bad["ticket_token"])
    html = panel_html(data, data["latest_session"], "Exit", True)
    assert "Unknown time" in html and "GOOD0002" in html and "<dd>--</dd>" in html


@pytest.mark.parametrize("utc,shown", [
    ("2026-12-28T18:28:00+00:00", "2026-12-28 23:58:00"),
    ("2026-12-28T18:30:00+00:00", "2026-12-29 00:00:00"),       # midnight in India
    ("2026-12-28T18:42:00Z", "2026-12-29 00:12:00"),
    ("2026-12-31T18:30:00+00:00", "2027-01-01 00:00:00"),
    ("2026-12-29T00:12:00+05:30", "2026-12-29 00:12:00"),       # already in India: not shifted again
])
def test_utc_is_shown_in_india_time_once(utc, shown):
    assert DISPLAY_ZONE.key == "Asia/Kolkata"
    assert f"{local(utc):%Y-%m-%d %H:%M:%S}" == shown


def test_every_stored_time_is_utc(db, hands):
    hands.set("2026-12-28 23:58:00")
    create_entry_session("51F22029", db)
    hands.set("2026-12-29 02:12:00")
    leave(db, "51F22029")
    stored = [value for table, column in (
        ("parking_sessions", "entry_time_utc"), ("parking_sessions", "exit_time_utc"),
        ("parking_sessions", "created_at_utc"), ("payments", "created_at_utc"), ("anpr_events", "created_at_utc"),
        ("exit_events", "created_at_utc"), ("exit_passage_evidence", "recorded_at_utc"),
    ) for (value,) in rows(db, f"SELECT {column} FROM {table}")]
    assert len(stored) == 9
    assert set(stored) == {"2026-12-28T18:28:00+00:00", "2026-12-28T20:42:00+00:00"}
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", timestamp()) and utc_now().tzinfo is timezone.utc


def test_receipt_activity_and_log_show_the_same_india_time(db, hands):
    hands.set("2026-12-28 21:10:00")
    token = create_entry_session("51F22029", db)["ticket_token"]
    hands.set("2026-12-29 00:12:05")
    state = ParkingState(lane=LaneController("Exit", DIGEST, db_path=db))
    for event in lane_events("51F22029"):
        state.notify(state.lane.apply(event))
        hands.passes(3)                 # the log must show the recorded time, not the later one
    data = get_dashboard_data(db, ticket_token=token)
    html = panel_html(data, data["latest_session"], "Exit", True)
    assert "2026-12-28 21:10:00" in html and "2026-12-29 00:12:11" in html      # receipt
    assert "29 Dec 00:12:11" in html                                            # recent activity
    assert [when for when, _ in state.log] == ["00:12:11", "00:12:08", "00:12:05"]


def test_short_stay_shows_the_seconds_that_decide_the_fee():
    start = datetime(2026, 12, 28, 23, 50, tzinfo=timezone.utc)
    assert _duration(start, start + timedelta(minutes=10, seconds=30)) == "10m 30s"
    assert _duration(start, None) == _duration(None, start) == "--"
