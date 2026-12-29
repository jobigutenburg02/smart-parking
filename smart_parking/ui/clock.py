"""The only place where stored UTC times become local times for display."""

import logging
from zoneinfo import ZoneInfo

from clock import parse_utc, utc_now
from config import DISPLAY_TIMEZONE

log = logging.getLogger(__name__)

DISPLAY_ZONE = ZoneInfo(DISPLAY_TIMEZONE)


def local(timestamp):
    """Convert a stored time for display. A missing or unusable one gives None."""
    if not timestamp:
        return None
    try:
        return parse_utc(timestamp).astimezone(DISPLAY_ZONE)
    except ValueError as error:
        log.warning("%s", error)
        return None


def now():
    return utc_now().astimezone(DISPLAY_ZONE)
