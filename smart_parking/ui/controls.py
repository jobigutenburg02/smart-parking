"""The setup strip under the video: lane, clip and settings."""

from pathlib import Path

import streamlit as st
from streamlit import runtime

from config import SAMPLES_DIR, VIDEO_TYPES, InferenceSettings
from pipeline.video import VideoError, browser_copy, list_samples, plays_in_browser, probe, store_upload
from ui import layouts
from ui.state import Setup


@st.cache_data(max_entries=32, show_spinner="Checking the video...")
def _probe(path, name, modified):
    return probe(path, name)


def _load(path, name):
    """Return the checked video and a URL the browser can stream."""
    video = _probe(str(path), name, path.stat().st_mtime)
    playable = path
    if not plays_in_browser(video):
        bar = st.progress(0.0, f"Converting {video.codec.upper()} video once so the browser can play it...")
        playable = browser_copy(video, progress=lambda done: bar.progress(done))
        bar.empty()
    mime = "video/webm" if playable.suffix.lower() == ".webm" else "video/mp4"
    # Streamlit's own media store: the browser streams the file by range request.
    url = runtime.get_instance().media_file_mgr.add(str(playable), mime, "parking-player")
    return video, url


def _add_upload(state):
    """Check a new upload, then select it."""
    upload = st.session_state.get("upload")
    if upload is None:
        return
    path = None
    try:
        path = store_upload(upload.getvalue(), upload.name)
        _probe(str(path), upload.name, path.stat().st_mtime)
    except (VideoError, OSError) as error:
        if path is not None:
            path.unlink(missing_ok=True)        # do not keep files that cannot be used
        state.upload_error = f"{upload.name}: {error}"
        return
    state.upload_error = None
    state.uploads[str(path)] = upload.name
    st.session_state["clip"] = str(path)


def _choose_clip(state):
    names = {str(path): path.name for path in list_samples(SAMPLES_DIR)}
    names |= {path: f"{name} (uploaded)" for path, name in state.uploads.items() if Path(path).exists()}
    if st.session_state.get("clip") not in names:
        st.session_state["clip"] = next(iter(names), None)
    select, upload = st.columns([0.68, 0.32], vertical_alignment="bottom")
    chosen = select.selectbox("Clip", list(names), format_func=names.get, key="clip",
                              placeholder="No clips yet. Upload a video.", disabled=not names)
    with upload.popover("Upload", use_container_width=True):
        st.file_uploader("Recorded lane video", type=list(VIDEO_TYPES), key="upload",
                         on_change=_add_upload, args=(state,))
        st.caption(f"You can also copy clips to {SAMPLES_DIR}.")
    if chosen is None:
        return None, None
    try:
        return _load(Path(chosen), names[chosen])
    except (VideoError, OSError) as error:
        st.error(f"{names[chosen]}: {error}")
        return None, None


def _choose_settings():
    defaults = InferenceSettings()
    sample_fps = st.slider("Frames analyzed per second", 1.0, 15.0, defaults.sample_fps, 0.5, key="sample_fps",
                           help="More frames give more votes per plate but need more computing time.")
    votes = st.slider("Matching reads needed", 2, 8, defaults.min_votes, key="min_votes",
                      help="How often the same text must be read before a plate is accepted.")
    detector = st.slider("Plate detection threshold", 0.05, 0.90, defaults.detector_confidence, 0.05, key="det_conf")
    ocr = st.slider("Text reading threshold", 0.30, 0.95, defaults.ocr_confidence, 0.05, key="ocr_conf")
    device = st.selectbox("Run the plate detector on", ["auto", "cpu"], key="device",
                          format_func={"auto": "Automatic (GPU if available)", "cpu": "CPU only"}.get)
    outside = st.checkbox("Also read plates outside the zone", defaults.read_outside_zone, key="read_outside",
                          help="Slower. Useful when a clip's plates never enter the zone.")
    st.caption("Changes apply the next time you start inference.")
    return InferenceSettings(sample_fps=sample_fps, detector_confidence=detector, ocr_confidence=ocr,
                             min_votes=votes, read_outside_zone=outside, device=device)


def controls(state):
    """Draw the strip. Returns the setup for the next run and the video URL."""
    with st.container(border=True, key="setup"):
        lane_column, clip_column, options_column = st.columns([0.17, 0.53, 0.30], gap="medium",
                                                              vertical_alignment="bottom")
        lane = lane_column.radio("Lane", ["Entry", "Exit"], horizontal=True, key="lane_mode")
        with clip_column:
            video, url = _choose_clip(state)
        with options_column:
            first, second = st.columns(2, vertical_alignment="bottom")
            with first.popover("Inference settings", use_container_width=True):
                settings = _choose_settings()
            direction = "Toward bottom"
            with second.popover("Exit settings", use_container_width=True, disabled=lane != "Exit"):
                if lane == "Exit":
                    direction = st.selectbox("Vehicle travel direction", ["Toward bottom", "Toward top"], key="direction")
                    state.approve_payments = st.checkbox(
                        "Simulate payment approval", True, key="approve_payments",
                        help="Turn off to demonstrate a declined payment. No real money is charged.")
                    state.draw_barrier = st.checkbox(
                        "Draw a barrier on the video", False, key="draw_barrier",
                        help="For clips without a real barrier. The label over the video always shows its state.")
                    st.caption("A vehicle has left once its plate is seen twice before and twice after the "
                               "passage line. Use Edit zone to move the line.")
        if state.upload_error:
            st.error(state.upload_error)
        if video:
            st.caption(f"{video.name}: {video.width} x {video.height}, {video.fps:.4g} fps, "
                       f"{video.duration:.1f} s, {video.codec.upper()}")
    if not video:
        return None, None
    return Setup(video, layouts.for_lane(video.digest, lane, direction), settings, lane), url
