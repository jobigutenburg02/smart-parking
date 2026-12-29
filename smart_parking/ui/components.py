"""Python side of the browser components."""

import streamlit.components.v1 as components

from config import DISPLAY_TIMEZONE, PROJECT_DIR

_player = components.declare_component("parking_player", path=str(PROJECT_DIR / "components" / "player"))
_panel = components.declare_component("parking_panel", path=str(PROJECT_DIR / "components" / "panel"))
_performance = components.declare_component("parking_performance",
                                            path=str(PROJECT_DIR / "components" / "performance"))


def video_player(on_change, **values):
    return _player(key="player", default=None, on_change=on_change, **values)


def dashboard_panel(html, channel):
    _panel(key="panel", default=None, html=html, channel=channel, time_zone=DISPLAY_TIMEZONE)


def performance_panel(**values):
    _performance(key="performance", default=None, **values)
