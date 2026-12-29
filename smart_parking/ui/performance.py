"""Performance panel, run downloads and the comparison of finished runs."""

import json

import streamlit as st

from clock import elapsed
from pipeline.metrics import SystemMonitor
from pipeline.report import frames_csv, run_report
from ui.components import performance_panel

REFRESH_SECONDS = 0.9
CHART_FRAMES = 240


@st.cache_resource(show_spinner=False)
def _monitor():
    return SystemMonitor()


def _values(state):
    run = state.run
    if run is None or run.state in ("idle", "starting"):
        return {"run_id": state.run_id, "summary": None}
    return {
        "run_id": state.run_id, "mode": run.mode, "summary": run.metrics.summary(), "devices": run.devices,
        "rows": [[t, round(det, 1), round(ocr, 1), round(total, 1)]
                 for t, det, ocr, _, total, _ in run.metrics.rows(CHART_FRAMES)],
        "sample_fps": run.settings.sample_fps, "budget_ms": 1000 / run.settings.sample_fps,
        "video_fps": run.video.fps, "system": _monitor().read(),
    }


def _cached_values(state):
    """Measure at most once a second, however often the page asks."""
    key = (state.run_id, state.run.state if state.run else None)
    cached = st.session_state.get("performance_values")
    if cached and cached[0] == key and (elapsed() - cached[1] < REFRESH_SECONDS or not (state.run and state.run.active)):
        return cached[2]
    values = _values(state)
    st.session_state["performance_values"] = (key, elapsed(), values)
    return values


def _remember(state):
    """Add a finished run to the comparison once."""
    run = state.run
    if run is None or run.active or not run.metrics.rows(1) or any(r["id"] == state.run_id for r in state.history):
        return
    summary = run.metrics.summary()
    plates = [e["plate"] for e in run.results()["events"] if e["type"] == "plate_locked"]
    state.history.append({
        "id": state.run_id, "Run": len(state.history) + 1, "Video": run.video.name,
        "Mode": "Live" if run.mode == "live" else "Full analysis", "Detector": run.devices.get("detector", ""),
        "Sampling (fps)": run.settings.sample_fps, "Analyzed": summary["processed"], "Dropped": summary["dropped"],
        "Inference avg (ms)": summary["inference_ms"]["avg"], "Inference P95 (ms)": summary["inference_ms"]["p95"],
        "Sustainable fps": summary["capacity_fps"], "Plates": ", ".join(plates) or "none",
    })


def performance_section(state):
    performance_panel(channel=state.channel, **_cached_values(state))
    _remember(state)
    run = state.run
    if run and not run.active and run.metrics.rows(1):
        left, right, _ = st.columns([1, 1, 2])
        left.download_button("Run statistics (JSON)", lambda: json.dumps(run_report(run, state.playback), indent=2),
                             "inference_run.json", "application/json", key="run_json", on_click="ignore",
                             use_container_width=True)
        right.download_button("Frame timings (CSV)", lambda: frames_csv(run), "frame_timings.csv", "text/csv",
                              key="run_csv", on_click="ignore", use_container_width=True)
    if state.history:
        with st.expander("Compare runs in this session"):
            st.dataframe([{k: v for k, v in row.items() if k != "id"} for row in state.history], hide_index=True,
                         column_config={name: st.column_config.NumberColumn(format="%.1f") for name in
                                        ("Inference avg (ms)", "Inference P95 (ms)", "Sustainable fps", "Sampling (fps)")})
