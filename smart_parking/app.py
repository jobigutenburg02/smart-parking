"""Smart parking: recorded-lane ANPR with simulated payment and barrier."""

import logging
import os
import sqlite3
from threading import Timer

import streamlit as st

from config import PROJECT_DIR
from database import initialize_database, upgrade_database
from ui.controls import controls
from ui.desk import manual_desk
from ui.history import billing_history
from ui.live_view import live_view
from ui.performance import performance_section
from ui.reports_view import reports
from ui.state import get_state

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


log = logging.getLogger(__name__)


def _preload():
    try:
        from vision import load_models

        load_models()
    except Exception:       # starting inference will show the same error on the page
        log.exception("Models could not be loaded in the background")


@st.cache_resource(show_spinner=False)
def prepare_database():
    """Run once per server process."""
    initialize_database()


@st.cache_resource(show_spinner="Backing up and updating the parking records...")
def _upgrade_once():
    upgrade_database()


def upgrade_records():
    """Upgrade older records. If that fails, parking and payments work without the
    billing history, and the upgrade is tried again at the next page update."""
    try:
        _upgrade_once()
    except (sqlite3.Error, OSError) as error:
        log.error("The parking records could not be upgraded: %s", error)
        st.warning(f"The billing history is not available yet, because the parking records could not be updated "
                   f"({error}). Nothing was changed. Parking and payments work normally.")


@st.cache_resource(show_spinner=False)
def preload_models():
    """Load the models once, shortly after the first page has been drawn."""
    if os.environ.get("PARKING_PRELOAD_MODELS", "1") == "1":
        timer = Timer(1.5, _preload)
        timer.name, timer.daemon = "parking-preload", True
        timer.start()


st.set_page_config(page_title="Smart Parking", page_icon="🚘", layout="wide",
                   initial_sidebar_state="collapsed")
st.html(PROJECT_DIR / "ui" / "page.css")
prepare_database()
upgrade_records()

state = get_state()
screen = st.container(key="screen")     # drawn first, filled once the controls are known
setup, video_url = controls(state)
state.use(setup)
# Set this after a new clip may have ended the run. Redrawing the page a second
# time here could bring back the old clip: a message sent by the player in between
# still carries the browser's previous selection.
state.page_active = state.running
with screen:
    live_view(video_url)
# Measurements refresh once a second during a run, and not at all otherwise.
st.fragment(performance_section, run_every=1.0 if state.running else None)(state)
# Follows new quotes while a clip is loaded for inference.
st.fragment(billing_history, run_every=2.0 if state.run else None)()
manual_desk(state)
reports()
preload_models()
