"""The main screen: dashboard panel beside the lane video."""

from html import escape
import sqlite3

import streamlit as st

import audit
from lane_controller import Notice
from reports import get_dashboard_data
from ui import layouts
from ui.components import dashboard_panel, video_player
from ui.panel import panel_html
from ui.state import get_state, on_player_message


def _run_values(state):
    """Results the browser does not have yet. Status is read first, so a
    finished run is never announced before its last results are sent."""
    run = state.run
    if not run:
        return {"run": None, "frames": [], "crops": {}, "events": [], "sequence": 0, "applied": []}
    status = run.status()
    return {"run": status, **run.results(state.acknowledged), "applied": sorted(state.lane.applied)}


def _barrier(state, ticket):
    if not state.lane or state.lane.lane != "Exit" or not ticket:
        return None
    return {"payment_pending": "closed", "paid": "open"}.get(ticket["status"])


def _log_html(entries):
    """The latest lane events, newest first."""
    if not entries:
        return '<div class="lane-log"><h2>LANE LOG</h2><p>Events appear here while the video plays.</p></div>'
    rows = "".join(f'<li class="{notice.level}"><time>{clock}</time><span>{escape(notice.text)}</span></li>'
                   for clock, notice in entries)
    return f'<div class="lane-log" role="log" tabindex="0" aria-label="Lane log"><h2>LANE LOG</h2><ol>{rows}</ol></div>'


@st.fragment
def live_view(video_url):
    """Only this part reruns while a video plays."""
    state = get_state()
    if state.running != state.page_active:
        st.rerun()          # let the rest of the page follow a start or stop
    setup = state.setup
    token = state.lane.current_token if state.lane else None
    audit.catch_up()
    data = get_dashboard_data(ticket_token=token)
    ticket = data["latest_session"] if token else None
    jumps = audit.jumps_by_session()
    warning = None
    if ticket:          # the lane's own copy still works if the history cannot be read
        warning = (audit.warning_text([jumps[ticket["id"]]]) if ticket["id"] in jumps
                   else state.lane.clock_warning(token))
    default = {"zone": layouts.DEFAULT_ZONE, "line_y": layouts.DEFAULT_LINE if setup and setup.lane == "Exit" else None}

    left, right = st.columns([0.36, 0.64], gap="small")
    with left:
        lane = setup.lane if setup else st.session_state.get("lane_mode", "Entry")
        dashboard_panel(panel_html(data, ticket, lane, automatic=setup is not None,
                                   warning=warning, flagged=jumps), state.channel)
    with right:
        video_player(
            on_player_message,
            video_url=video_url,
            video_width=setup.video.width if setup else None,
            video_height=setup.video.height if setup else None,
            layout={"zone": setup.layout.zone, "line_y": setup.layout.line_y} if setup else None,
            default_layout=default,
            channel=state.channel, run_id=state.run_id, command_ack=state.command_ack,
            stale=state.stale, toast=state.toast, barrier=_barrier(state, ticket),
            draw_barrier=state.draw_barrier,
            **_run_values(state),
        )
        _actions(state, ticket)
        st.html(_log_html(list(state.log)))


def _retry_payment(state, quote):
    """Charge the existing quote again. It is not recalculated."""
    if state.lane is None:
        return
    state.lane.approve_payments = True
    try:
        state.notify(state.lane.pay(quote))
    except (ValueError, sqlite3.Error) as error:
        state.notify(Notice("error", f"{quote['plate_text']}: the payment was not completed ({error}). "
                                     "Try again. A paid ticket is never charged twice.", "NOT PAID"))


def _save_all(state):
    if state.run and state.lane:
        state.apply([event["id"] for event in state.unapplied_events()])


def _actions(state, ticket):
    # Callbacks run once per click, before the page is drawn, so a click that
    # arrives together with a page refresh cannot end in an error message.
    run = state.run
    if ticket and ticket["status"] == "payment_pending" and ticket["payment_status"] == "failed":
        quote = {"ticket_token": ticket["ticket_token"], "plate_text": ticket["plate_text"]}
        st.button("Retry simulated payment", key="retry_payment", on_click=_retry_payment, args=(state, quote))
    if run and run.mode == "analysis" and run.state == "completed":
        waiting = state.unapplied_events()
        if waiting:
            st.caption(f"{len(waiting)} lane events found. They are saved as the video plays past them, "
                       "or you can save them all now.")
            st.button("Save all events now", key="apply_all", on_click=_save_all, args=(state,))
