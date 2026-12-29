"""Manual desk: typed entries and exits, plate photos, and stuck sessions."""

import logging
import sqlite3

import streamlit as st

from billing import rupees
from config import TARIFF
from database import create_entry_session, list_open_sessions, record_anpr_event, send_to_review
from exit_workflow import start_simulated_exit
from sessions import prepare_exit

log = logging.getLogger(__name__)


def _enter(plate):
    session = create_entry_session(plate)
    return f"Entry saved for {session['plate_text']} (PK-{session['id']:05d})."


def _leave(plate, approve):
    quote = prepare_exit(plate, TARIFF)
    if quote is None:
        raise ValueError("No open session was found for that plate.")
    result = start_simulated_exit(quote["ticket_token"], approve)
    if result["status"] == "payment_failed":
        raise ValueError(f"Payment of {rupees(result['amount_cents'])} was declined. The barrier stays closed.")
    warning = f" {quote['clock_warning']}" if quote["clock_warning"] else ""
    if quote["replaced_fee_cents"] is not None:
        warning = f" The fee was updated from {rupees(quote['replaced_fee_cents'])}.{warning}"
    return (f"{quote['plate_text']} paid {rupees(result['amount_cents'])} and the demo barrier is open. "
            f"Play an exit clip of this vehicle to record it leaving.{warning}")


def _submit(action, *values):
    """Run a form action and keep its outcome for the next page draw."""
    try:
        st.session_state["desk_notice"] = ("success", action(*values))
    except ValueError as error:
        st.session_state["desk_notice"] = ("error", str(error))
    except sqlite3.Error as error:
        log.error("Manual desk action failed: %s", error)
        st.session_state["desk_notice"] = ("error", f"The parking records could not be used ({error}). Try again. "
                                                    "A paid ticket is never charged twice.")


def _submit_plate(field, action, *extra):
    _submit(action, st.session_state[field], *extra)
    if st.session_state["desk_notice"][0] == "success":
        st.session_state[field] = ""


def _read_photos(files, lane, approve):
    from vision import recognize_plate_frames

    try:
        result = recognize_plate_frames([file.getvalue() for file in files[:5]])
    except Exception as error:      # model and image errors must reach the page
        log.exception("Plate photo reading failed")
        st.session_state["desk_notice"] = ("error", f"Plate reading failed: {error}")
        return
    if not result:
        record_anpr_event(lane, "images", "no_read")
        st.session_state["desk_notice"] = ("warning", "No readable plate was found in those photos.")
        return
    try:
        record_anpr_event(lane, "images", "read", result["text"], result["confidence"])
    except ValueError:
        st.session_state["desk_notice"] = ("warning", f"'{result['text']}' does not look like a complete plate.")
        return
    summary = f"{result['text']}, {result['confidence']:.0%}, {result['votes']} of {result['frames_total']} photos"
    stable = (result["votes"] >= 3 and result["votes"] / result["frames_total"] >= 0.6
              and result["confidence"] >= 0.70)
    if stable:
        _submit(*((_enter, result["text"]) if lane == "Entry" else (_leave, result["text"], approve)))
        return
    st.session_state["entry_plate" if lane == "Entry" else "exit_plate"] = result["text"]
    st.session_state["desk_notice"] = ("info", f"Best read: {summary}. Check it, then use the form.")


def manual_desk(state):
    notice = st.session_state.pop("desk_notice", None)
    with st.expander("Manual desk", expanded=notice is not None):
        if notice:
            getattr(st, notice[0])(notice[1])
        entry, leaving, photos, stuck = st.columns(4, gap="medium")
        with entry, st.form("manual_entry_form", border=False):
            st.markdown("##### Record an entry")
            st.text_input("Plate number", placeholder="Example: TEST456", key="entry_plate")
            st.form_submit_button("Record entry", on_click=_submit_plate, args=("entry_plate", _enter))
        with leaving, st.form("manual_exit_form", border=False):
            st.markdown("##### Take an exit payment")
            st.text_input("Plate at exit", placeholder="Example: TEST456", key="exit_plate")
            st.form_submit_button("Quote and pay", on_click=_submit_plate,
                                  args=("exit_plate", _leave, state.approve_payments))
        with photos:
            st.markdown("##### Read plate photos")
            files = st.file_uploader("Up to 5 photos of one plate", type=["jpg", "jpeg", "png"],
                                     accept_multiple_files=True, key="plate_photos")
            if files:
                st.image([file.getvalue() for file in files[:5]], width=90)
                if len(files) > 5:
                    st.caption("Only the first 5 photos are used.")
            st.button("Read plate", key="read_photos", disabled=not files, on_click=_read_photos,
                      args=(files, st.session_state.get("lane_mode", "Entry"), state.approve_payments))
        with stuck:
            st.markdown("##### Close a stuck session")
            sessions = list_open_sessions()
            chosen = st.selectbox(
                "Open session", sessions, key="stuck_session", index=None, placeholder="Choose a session",
                format_func=lambda s: f"{s['plate_text']}  PK-{s['id']:05d}  {s['status'].replace('_', ' ')}")
            st.button("Send to review", key="send_review", disabled=chosen is None, on_click=_submit,
                      args=(_review, chosen), help="Use this when a vehicle left without being seen.")


def _review(session):
    send_to_review(session["ticket_token"])
    return f"{session['plate_text']} (PK-{session['id']:05d}) was sent to review."
