"""Draw the whole page with Streamlit's test runner. No models are loaded."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "app.py")


@pytest.fixture
def app():
    from config import DB_PATH
    from database import initialize_database

    DB_PATH.unlink(missing_ok=True)
    initialize_database()
    return AppTest.from_file(APP, default_timeout=30)


def test_page_opens_without_a_video(app):
    app.run()
    assert not app.exception
    assert app.radio(key="lane_mode").value == "Entry"
    assert app.selectbox(key="clip").value is None and app.selectbox(key="clip").disabled


def test_manual_entry_then_exit(app):
    app.run()
    app.text_input(key="entry_plate").set_value("test-456")
    app.button("FormSubmitter:manual_entry_form-Record entry").click().run()
    assert "TEST456" in app.success[0].value
    app.text_input(key="exit_plate").set_value("TEST456")
    app.button("FormSubmitter:manual_exit_form-Quote and pay").click().run()
    assert not app.exception and "paid Rs 0 " in app.success[0].value


def test_manual_errors_are_shown(app):
    app.run()
    app.text_input(key="exit_plate").set_value("NOBODY1")
    app.button("FormSubmitter:manual_exit_form-Quote and pay").click().run()
    assert "No open session" in app.error[0].value


def test_exit_lane_shows_its_own_controls(app):
    app.run()
    app.radio(key="lane_mode").set_value("Exit").run()
    assert not app.exception
    assert app.checkbox(key="approve_payments").value and app.selectbox(key="direction").value == "Toward bottom"


def test_player_messages_drive_the_run(monkeypatch):
    """Start, draw a zone and stop, as the player sends them."""
    from dataclasses import dataclass, field

    from config import InferenceSettings
    from ui import layouts
    from ui.state import ParkingState, Setup

    @dataclass
    class FakeRun:
        video: object
        layout: object
        settings: object
        mode: str
        page_open: object = None
        active: bool = True
        calls: list = field(default_factory=list)

        def start(self):
            self.calls.append("start")

        def stop(self, timeout=None):
            self.active = False

        def set_playhead(self, *values):
            self.calls.append(values)

    monkeypatch.setattr("ui.state.InferenceRun", FakeRun)
    video = type("Video", (), {"digest": "f" * 64})()
    state = ParkingState()
    state.use(Setup(video, layouts.for_lane(video.digest, "Exit", "Toward bottom"), InferenceSettings(), "Exit"))
    message = {"time": 1.5, "playing": True, "rate": 1.0, "ack": 0, "run_id": None}
    state.handle({**message, "commands": [{"id": 1, "type": "start", "mode": "live"}]})
    assert state.running and state.run.calls == ["start"]
    state.handle({**message, "run_id": state.run_id, "commands": [{"id": 1, "type": "start"}]})     # repeated send
    assert state.run.calls == ["start", (1.5, True, 1.0)]
    zone = [[0.2, 0.3], [0.7, 0.3], [0.8, 0.9], [0.1, 0.9]]
    state.handle({**message, "run_id": state.run_id, "commands": [{"id": 2, "type": "layout", "zone": zone, "line_y": 0.6}]})
    assert state.setup.layout.line_y == 0.6 and state.stale
    state.handle({**message, "run_id": state.run_id, "commands": [{"id": 3, "type": "layout", "zone": "x", "line_y": 2}]})
    assert "not saved" in state.log[0][1].text and state.setup.layout.line_y == 0.6
    state.handle({**message, "run_id": state.run_id, "commands": [{"id": 4, "type": "stop"}]})
    assert not state.running


def test_switching_clips_during_a_run_draws_the_page_once(app, monkeypatch):
    """A second draw could restore the previous clip from a late player message."""
    from config import SAMPLES_DIR
    from test_pipeline import make_video
    from ui.state import ParkingState

    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    clips = [make_video(SAMPLES_DIR / name, cars=(0,), seconds=0.4, gap=0.2, fps=fps)
             for name, fps in (("first.mp4", 10), ("second.mp4", 12))]
    try:
        app.run()
        assert not app.exception and app.selectbox(key="clip").value == str(clips[0])
        state = app.session_state["parking"]
        stopped = []
        state.run = type("Run", (), {"active": True, "stop": lambda self, timeout: stopped.append(1)})()
        state.run_setup, draws, use = state.setup, [], ParkingState.use
        monkeypatch.setattr(ParkingState, "use", lambda self, setup: (draws.append(setup.video.name), use(self, setup)))
        app.selectbox(key="clip").select(str(clips[1])).run()
        assert draws == ["second.mp4"] and stopped == [1] and not app.exception
    finally:
        for clip in clips:
            clip.unlink()


@pytest.fixture
def busy_database(monkeypatch):
    """Let a test hold the database lock, with short waits."""
    import sqlite3

    from config import DB_PATH

    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.1}))
    blocker = connect(DB_PATH, isolation_level=None, check_same_thread=False)
    yield blocker
    blocker.close()


def test_retry_button_while_the_database_is_busy_then_free(app, busy_database):
    from datetime import datetime, timedelta, timezone

    from database import create_entry_session
    from lane_controller import LaneController

    token = create_entry_session("51F22029")["ticket_token"]
    entered = (datetime.now(timezone.utc) - timedelta(minutes=65)).isoformat(timespec="seconds")
    busy_database.execute("UPDATE parking_sessions SET entry_time_utc = ?", (entered,))
    lane = LaneController("Exit", "a" * 64, approve_payments=False)
    for kind in ("plate_locked", "payment_due"):
        lane.apply({"id": kind, "type": kind, "vehicle": "v", "plate": "51F22029", "confidence": 0.9})
    app.run()
    app.session_state["parking"].lane = lane
    app.run()
    busy_database.execute("BEGIN IMMEDIATE")
    app.button(key="retry_payment").click().run()
    state = app.session_state["parking"]
    assert not app.exception and "payment was not completed" in state.log[0][1].text
    busy_database.execute("ROLLBACK")
    app.button(key="retry_payment").click().run()
    assert not app.exception and "paid Rs 5." in state.log[0][1].text
    paid = busy_database.execute("SELECT p.status, p.amount_cents FROM payments p JOIN parking_sessions s "
                                 "ON s.id = p.session_id WHERE s.ticket_token = ?", (token,)).fetchall()
    assert paid == [("failed", 500), ("confirmed", 500)]


def test_manual_desk_reports_a_busy_database(app, busy_database):
    app.run()
    busy_database.execute("BEGIN IMMEDIATE")
    app.text_input(key="entry_plate").set_value("TEST456")
    app.button("FormSubmitter:manual_entry_form-Record entry").click().run()
    assert not app.exception and "Try again" in app.error[0].value
    busy_database.execute("ROLLBACK")
    app.button("FormSubmitter:manual_entry_form-Record entry").click().run()
    assert "TEST456" in app.success[0].value


def history_table(app):
    return next((frame.value for frame in app.dataframe if "Event" in frame.value.columns), None)


def test_history_and_clock_warning_are_shown_again_after_refresh_and_restart(app):
    import sqlite3

    import streamlit as st

    import audit
    from config import DB_PATH
    from database import create_entry_session
    from sessions import prepare_exit

    session = create_entry_session("51F22029")
    prepare_exit("51F22029")
    jump = audit.Entry("clock:test", "clock_warning", session["id"], "51F22029", session["entry_time_utc"],
                       "system clock", "Moved.", clock_jump_seconds=7200.0)
    connection = sqlite3.connect(DB_PATH)
    with connection:
        assert audit.add(connection, [jump]) == []
    connection.close()
    for _ in range(2):                          # a new browser session, then also a new server process
        page = AppTest.from_file(APP, default_timeout=30).run()
        assert not page.exception
        assert sorted(history_table(page)["Event"]) == ["Clock warning", "First quote"]
        assert any("120 min" in w.value and "51F22029 (PK-00001)" in w.value for w in page.warning)
        st.cache_resource.clear()
        audit._unsaved.clear()
        audit._handled.clear()


@pytest.fixture
def old_records():
    """Replace the app's database with one from before the billing history."""
    import sqlite3

    import streamlit as st

    from config import DB_PATH

    DB_PATH.unlink(missing_ok=True)
    connection = sqlite3.connect(DB_PATH)
    connection.executescript((Path(__file__).parent / "legacy_schema.sql").read_text())
    connection.execute("INSERT INTO parking_sessions VALUES (1, 'T1', '51G51008', '2026-12-27T10:00:00+00:00', NULL, "
                       "'active', NULL, '2026-12-27T10:00:00+00:00')")
    connection.commit()
    st.cache_resource.clear()
    folder = DB_PATH.parent / "backups"
    yield folder
    connection.close()
    st.cache_resource.clear()
    if folder.is_dir():
        for file in folder.iterdir():
            file.unlink()
        folder.rmdir()


def test_opening_the_page_upgrades_older_records_after_a_backup(old_records):
    page = AppTest.from_file(APP, default_timeout=30).run()
    assert not page.exception and not page.warning
    assert len(list(old_records.glob("*-before-v1.db"))) == 1
    page.run()
    assert len(list(old_records.iterdir())) == 1
    assert "51G51008" in page.selectbox(key="stuck_session").options[0]


def test_page_works_when_the_upgrade_fails_and_tries_again(old_records):
    old_records.write_text("a file is in the way of the backup folder")
    page = AppTest.from_file(APP, default_timeout=30).run()
    assert not page.exception and "Nothing was changed" in page.warning[0].value
    page.text_input(key="exit_plate").set_value("51G51008")
    page.button("FormSubmitter:manual_exit_form-Quote and pay").click().run()
    assert not page.exception and "paid Rs" in page.success[0].value
    old_records.unlink()
    page.run()
    assert not page.exception and not page.warning
    assert list(history_table(page)["Event"]) == ["First quote"]       # the waiting entry was saved
