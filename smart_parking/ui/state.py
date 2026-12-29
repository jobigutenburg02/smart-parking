"""Per-visitor state: the inference run, the lane, and events from the player."""

from collections import deque
from dataclasses import dataclass, field, replace
import logging
import sqlite3
from uuid import uuid4

import streamlit as st
from streamlit import runtime
from streamlit.runtime.scriptrunner import get_script_run_ctx

from lane_controller import LaneController, Notice
from pipeline.engine import InferenceRun
from ui import clock, layouts

log = logging.getLogger(__name__)


def _page_watch():
    """Return a check for whether this visitor's page is still connected."""
    context = get_script_run_ctx()
    if context is None or not runtime.exists():
        return None
    return lambda: runtime.get_instance().is_active_session(context.session_id)


@dataclass(frozen=True)
class Setup:
    """What the next inference run will use."""

    video: object
    layout: object
    settings: object
    lane: str


@dataclass
class ParkingState:
    channel: str = field(default_factory=lambda: uuid4().hex)
    setup: Setup | None = None
    run: InferenceRun | None = None
    run_id: str | None = None
    run_setup: Setup | None = None
    lane: LaneController | None = None
    acknowledged: int = 0           # last result the browser confirmed
    command_ack: int = 0            # last player command handled here
    approve_payments: bool = True
    draw_barrier: bool = False
    log: deque = field(default_factory=lambda: deque(maxlen=50))    # (clock time, notice), newest first
    uploads: dict = field(default_factory=dict)     # path -> original name
    upload_error: str | None = None
    page_active: bool = False       # whether the last full page draw saw a running inference
    toast: dict | None = None
    playback: list = field(default_factory=list)    # displayed fps readings from the browser
    history: list = field(default_factory=list)     # finished runs, for comparison

    def notify(self, notice):
        if notice is None:
            return
        when = clock.local(notice.at_utc) or clock.now()
        self.log.appendleft((when.strftime("%H:%M:%S"), notice))
        if notice.alert:
            self.toast = {"id": uuid4().hex, "level": notice.level, "text": notice.alert}

    # Inference ------------------------------------------------------------

    def use(self, setup):
        """Adopt the page's current choices. A new video or lane ends the run."""
        old = self.run_setup
        if self.run and (setup is None or old.video.digest != setup.video.digest or old.lane != setup.lane):
            self.clear_run()
        self.setup = setup

    def clear_run(self):
        if self.run:
            self.run.stop(timeout=1.0)
        self.run = self.run_id = self.run_setup = self.lane = None
        self.acknowledged = 0
        self.playback = []

    def start(self, mode):
        if self.setup is None:
            return
        self.clear_run()
        setup = self.setup
        self.run = InferenceRun(setup.video, setup.layout, setup.settings, mode, page_open=_page_watch())
        self.run_id, self.run_setup = uuid4().hex, setup
        self.lane = LaneController(setup.lane, setup.video.digest)
        self.run.start()

    @property
    def running(self):
        return bool(self.run and self.run.active)

    def save_layout(self, zone, line_y):
        """Store a zone drawn on the video and use it for the next run."""
        if self.setup is None:
            return
        try:
            layouts.save(self.setup.video.digest, zone, line_y)
        except (TypeError, ValueError, OSError) as error:
            self.notify(Notice("error", f"The zone was not saved: {error}", "ZONE NOT SAVED"))
            return
        layout = layouts.for_lane(self.setup.video.digest, self.setup.lane, self.setup.layout.direction)
        self.setup = replace(self.setup, layout=layout)
        self.notify(Notice("info", "Monitoring zone saved for this clip.", "ZONE SAVED"))

    @property
    def stale(self):
        """Whether the zone or settings changed after this run started."""
        return bool(self.run and self.run_setup != self.setup)

    # Player messages ------------------------------------------------------

    def handle(self, message):
        """Process one message from the player."""
        for command in sorted(message.get("commands") or [], key=lambda c: c["id"]):
            if command["id"] <= self.command_ack:
                continue
            self.command_ack = command["id"]
            if command["type"] == "start":
                self.start(command.get("mode", "live"))
            elif command["type"] == "stop" and self.run:
                self.run.stop(timeout=1.0)
            elif command["type"] == "layout":
                self.save_layout(command.get("zone"), command.get("line_y"))
        if self.run is None or message.get("run_id") != self.run_id:
            return
        self.run.set_playhead(float(message["time"]), bool(message["playing"]), float(message.get("rate", 1)))
        self.acknowledged = int(message.get("ack", 0))
        if message.get("playback"):
            self.playback.append(float(message["playback"]["fps"]))
        self.apply(message.get("reached") or [])

    def apply(self, event_ids):
        """Write played events to the parking records, in video order."""
        events = [e for e in (self.run.event(i) for i in event_ids) if e]
        self.lane.approve_payments = self.approve_payments
        for event in sorted(events, key=lambda e: e["time"]):
            try:
                self.notify(self.lane.apply(event))
            except sqlite3.Error as error:
                # Keep the order: later events of this vehicle need this one. The
                # player sends unsaved events again until they are saved.
                log.error("Could not save a lane event: %s", error)
                notice = Notice("error", f"{event.get('plate') or 'A vehicle'}: the parking record could not be "
                                         f"saved ({error}). Trying again.", "RECORD NOT SAVED")
                if not self.log or self.log[0][1].text != notice.text:
                    self.notify(notice)
                return

    def unapplied_events(self):
        if not self.run:
            return []
        return [e for e in self.run.results()["events"] if e["id"] not in self.lane.applied]


def get_state():
    if "parking" not in st.session_state:
        st.session_state["parking"] = ParkingState()
    return st.session_state["parking"]


def on_player_message():
    message = st.session_state.get("player")
    if message:
        get_state().handle(message)
