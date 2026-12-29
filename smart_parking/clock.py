"""Timekeeping for the whole app. Nothing else may read a system clock.

* Records use the system's UTC time. It survives restarts and is shared by every
  process, so a stay is always the difference between two stored UTC times.
* Durations inside a running process use time.monotonic_ns(). Those values mean
  nothing after a restart and are never stored.
* Comparing the two shows when the system time was changed while the app ran.
"""

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
from threading import Lock
import time

log = logging.getLogger(__name__)

SECOND = 1_000_000_000
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
SMALL_STEP_SECONDS = 5.0        # corrections up to this size are normal
RATE_ALLOWANCE = 0.12           # WSL was seen running its clocks 7 to 10% slow


@dataclass(frozen=True)
class ClockChange:
    """A jump of the system time that passing time does not explain."""

    before: datetime
    after: datetime
    seconds: float

    def affects(self, start):
        """Return whether this jump may be part of a stay that began at this UTC time.

        A stay that began in the second when the jump was noticed came after it.
        Once the time was set back, a start can fall into hours that occurred
        twice. Such a stay is included, because a needless check is harmless.
        """
        return start <= self.before and start != self.after.replace(microsecond=0)


def _raw_ns():
    """The hardware counter, which time synchronization never adjusts."""
    if not hasattr(time, "CLOCK_MONOTONIC_RAW"):
        return None
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC_RAW)


class Clock:
    """The system clocks. Tests pass their own functions instead."""

    def __init__(self, wall_ns=time.time_ns, monotonic_ns=time.monotonic_ns, raw_ns=_raw_ns):
        self._wall_ns, self._monotonic_ns, self._raw_ns = wall_ns, monotonic_ns, raw_ns
        self._lock = Lock()
        self._seen_wall, self._seen_monotonic = wall_ns(), monotonic_ns()
        self._latest = self._seen_wall
        self._changes = deque(maxlen=50)

    def utc_now(self):
        """Return the current time with its UTC time zone.

        A small backward correction is waited out, so that an exit can never be
        stamped before the entry that came first. Larger changes are followed.
        """
        with self._lock:
            wall, monotonic = self._wall_ns(), self._monotonic_ns()
            self._watch(wall, monotonic)
            if 0 < self._latest - wall <= SMALL_STEP_SECONDS * SECOND:
                wall = self._latest
            self._latest = wall
            return _moment(wall)

    def _watch(self, wall, monotonic):
        passed = monotonic - self._seen_monotonic
        jump = (wall - self._seen_wall) - passed
        if abs(jump) > SMALL_STEP_SECONDS * SECOND + RATE_ALLOWANCE * passed:
            change = ClockChange(_moment(self._seen_wall + passed), _moment(wall), jump / SECOND)
            self._changes.append(change)
            log.warning("The system time moved by %+.0f s. The computer slept, or its clock was corrected.",
                        change.seconds)
        self._seen_wall, self._seen_monotonic = wall, monotonic

    def changes(self):
        """Return the jumps noticed since the app started, after checking for a new one."""
        self.utc_now()
        with self._lock:
            return list(self._changes)

    def elapsed(self):
        """Seconds on the monotonic clock. Only differences are meaningful."""
        return self._monotonic_ns() / SECOND

    def mark(self):
        return self._monotonic_ns(), self._raw_ns()

    def timer_error(self, mark):
        """Return how far the monotonic clock ran off since a mark, in percent.

        The kernel may slow the monotonic clock down to correct the time. None
        means it is too early to tell, or that there is no counter to compare.
        """
        started, raw_started = mark
        monotonic, raw = self.mark()
        if raw is None or raw_started is None or raw - raw_started < 5 * SECOND:
            return None
        return ((monotonic - started) / (raw - raw_started) - 1) * 100


def _moment(wall_ns):
    return EPOCH + timedelta(microseconds=wall_ns // 1000)


_clock = Clock()


@contextmanager
def use_clock(clock):
    """Run a block with a controlled clock. For tests."""
    global _clock
    previous, _clock = _clock, clock
    try:
        yield clock
    finally:
        _clock = previous


def utc_now():
    return _clock.utc_now()


def timestamp():
    """Return the current time as it is stored: UTC, whole seconds, with offset."""
    return utc_now().isoformat(timespec="seconds")


def changes():
    return _clock.changes()


def elapsed():
    return _clock.elapsed()


def mark():
    return _clock.mark()


def timer_error(since):
    return _clock.timer_error(since)


def parse_utc(value):
    """Turn a stored time into a datetime in UTC, or raise ValueError.

    A time without a time zone is refused. Guessing one could change a fee by
    hours.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError("The recorded time is missing.")
    text = value.strip()
    if text[-1] in "zZ":
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
        if moment.utcoffset() is None:
            raise ValueError(f"The recorded time '{value}' has no time zone.")
        return moment.astimezone(timezone.utc)
    except OverflowError:
        raise ValueError(f"The recorded time '{value}' is not usable.") from None
    except ValueError as error:
        if "time zone" in str(error):
            raise
        raise ValueError(f"The recorded time '{value}' is not a valid time.") from None
