"""Remember the monitoring zone drawn for each clip."""

import json
import logging
import math

from config import DB_PATH
from pipeline.tracking import LaneLayout

log = logging.getLogger(__name__)

STORE = DB_PATH.with_name("lane_layouts.json")
DEFAULT_ZONE = ((0.28, 0.42), (0.72, 0.42), (0.90, 0.94), (0.10, 0.94))    # clockwise from top left
DEFAULT_LINE = 0.75


def check(zone, line_y):
    """Return a clean (zone, line_y), or raise ValueError if it is unusable."""
    points = tuple((float(x), float(y)) for x, y in zone)
    if len(points) != 4 or not all(math.isfinite(v) and 0 <= v <= 1 for point in points for v in point):
        raise ValueError("The zone needs four corners inside the picture.")
    top_left, top_right, bottom_right, bottom_left = points
    if (top_left[0] >= top_right[0] or bottom_left[0] >= bottom_right[0]
            or top_left[1] >= bottom_left[1] or top_right[1] >= bottom_right[1]):
        raise ValueError("The zone corners cross each other.")
    line_y = float(line_y)
    if not (min(top_left[1], top_right[1]) < line_y < max(bottom_left[1], bottom_right[1])):
        raise ValueError("The passage line must be inside the zone.")
    return points, line_y


def _read():
    try:
        return json.loads(STORE.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        log.warning("Saved zones could not be read; using the default zone", exc_info=True)
        return {}


def load(digest):
    saved = _read().get(digest)
    if saved:
        try:
            return check(saved["zone"], saved["line_y"])
        except (KeyError, TypeError, ValueError):
            log.warning("Ignoring an invalid saved zone")
    return DEFAULT_ZONE, DEFAULT_LINE


def save(digest, zone, line_y):
    """Save the zone. The entry lane sends no line, so the stored line keeps its
    relative position inside the zone, even though it is not visible there."""
    if line_y is None:
        old_zone, old_line = load(digest)
        old, new = ([float(y) for _, y in corners] for corners in (old_zone, zone))
        share = (old_line - min(old)) / (max(old) - min(old))
        line_y = round(min(new) + share * (max(new) - min(new)), 4)
    zone, line_y = check(zone, line_y)
    layouts = {**_read(), digest: {"zone": zone, "line_y": line_y}}
    STORE.parent.mkdir(parents=True, exist_ok=True)
    partial = STORE.with_suffix(".tmp")
    partial.write_text(json.dumps(layouts, indent=1))
    partial.replace(STORE)


def for_lane(digest, lane, direction):
    """Build the layout for a run. Only the exit lane has a passage line."""
    zone, line_y = load(digest)
    return LaneLayout(zone, line_y if lane == "Exit" else None, direction)
