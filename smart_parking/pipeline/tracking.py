"""Follow several plates through a lane and vote on their text."""

from dataclasses import dataclass, field
import math

import cv2
import numpy as np

from passage_detection import MAX_TRACK_SECONDS, detect_crossing
from plates import is_plate, lookalike_key

LOST_AFTER_SECONDS = 1.0        # a plate unseen for this long has left
SAME_VEHICLE_SECONDS = 10.0     # the same plate again within this time is one vehicle
PAYMENT_DELAY_SECONDS = 0.8     # shows the unpaid receipt before the simulated payment
NO_READ_MIN_SAMPLES = 4         # ignore plates that only touch the zone
NO_READ_MIN_CONFIDENCE = 0.45   # ignore weak detections that are probably not plates


@dataclass(frozen=True)
class LaneLayout:
    """Monitoring zone and passage line, in 0-1 frame coordinates."""

    zone: tuple
    line_y: float | None = None
    direction: str = "Toward bottom"

    def contains(self, x, y):
        polygon = np.array(self.zone, dtype=np.float32)
        return cv2.pointPolygonTest(polygon, (float(x), float(y)), False) >= 0


@dataclass
class Track:
    id: int
    box: tuple                  # pixels
    confidence: float
    first_seen: float
    last_seen: float
    velocity: tuple = (0.0, 0.0)
    hits: int = 1
    in_zone: bool = False
    zone_samples: int = 0
    zone_confidence: float = 0.0
    zone_from: float | None = None
    zone_until: float | None = None
    reads: list = field(default_factory=list)       # (text, confidence)
    path: list = field(default_factory=list)        # recent centers, in or out of the zone
    heights: list = field(default_factory=list)     # lowest and highest y inside the zone
    text: str = ""              # leading candidate, then the locked plate
    vehicle: str | None = None  # set once the plate is locked

    @property
    def center(self):
        x1, y1, x2, y2 = self.box
        return (x1 + x2) / 2, (y1 + y2) / 2

    @property
    def status(self):
        if self.vehicle:
            return "LOCKED"
        return "READING" if self.in_zone else "IDLE"


@dataclass
class Vehicle:
    id: str
    plate: str
    locked_at: float
    last_seen: float
    passed: bool = False
    missed: bool = False


class PlateTracker:
    """Match detections over time and report lane events."""

    def __init__(self, layout, settings, width, height):
        self.layout, self.settings = layout, settings
        self.width, self.height = width, height
        self.tracks = []
        self.vehicles = []
        self._events = []
        self._next_id = 1
        self._last_time = None

    # Matching -------------------------------------------------------------

    def _match_cost(self, track, box, elapsed):
        """Return the distance as a share of the allowed distance (1 = limit)."""
        x, y = track.center
        px, py = x + track.velocity[0] * elapsed, y + track.velocity[1] * elapsed
        bx, by = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        width, new_width = track.box[2] - track.box[0], box[2] - box[0]
        if not 0.4 < new_width / max(1, width) < 2.5:
            return math.inf
        speed = math.hypot(*track.velocity)
        drift = 0.6 if track.hits == 1 else 0.35
        limit = 1.5 * width + (drift * self.width + 0.5 * speed) * elapsed
        return math.hypot(bx - px, by - py) / limit

    def update(self, time, detections):
        """Add one frame of (x1, y1, x2, y2, confidence) boxes; return its tracks."""
        if self._last_time is not None and not 0 <= time - self._last_time <= LOST_AFTER_SECONDS * 2:
            self.reset()
        self._last_time = time
        self._drop_lost(time)

        pairs = sorted(
            ((self._match_cost(track, box, time - track.last_seen), t, d)
             for t, track in enumerate(self.tracks) for d, box in enumerate(detections)),
            key=lambda pair: pair[0],
        )
        matched_tracks, matched_boxes, seen = set(), set(), []
        for cost, t, d in pairs:
            if cost > 1:
                break
            if t in matched_tracks or d in matched_boxes:
                continue
            matched_tracks.add(t)
            matched_boxes.add(d)
            seen.append(self._move(self.tracks[t], time, detections[d]))
        for d, box in enumerate(detections):
            if d not in matched_boxes:
                track = Track(self._next_id, tuple(box[:4]), box[4], time, time)
                self._next_id += 1
                self.tracks.append(track)
                seen.append(track)
        for track in seen:
            self._place(track, time)
        return seen

    def _move(self, track, time, box):
        elapsed = time - track.last_seen
        old = track.center
        track.box, track.confidence = tuple(box[:4]), box[4]
        if elapsed > 0:
            new = track.center
            velocity = ((new[0] - old[0]) / elapsed, (new[1] - old[1]) / elapsed)
            keep = 0.0 if track.hits == 1 else 0.4
            track.velocity = tuple(keep * a + (1 - keep) * b for a, b in zip(track.velocity, velocity))
        track.last_seen = time
        track.hits += 1
        return track

    def _place(self, track, time):
        x, y = track.center[0] / self.width, track.center[1] / self.height
        track.in_zone = self.layout.contains(x, y)
        if track.in_zone:
            track.zone_samples += 1
            track.zone_confidence += (track.confidence - track.zone_confidence) / track.zone_samples
            track.zone_from = time if track.zone_from is None else track.zone_from
            track.zone_until = time
            track.heights = [min([y, *track.heights]), max([y, *track.heights])]
        # The path covers the approach and the departure too. A plate may be hidden
        # inside the zone, and a car may turn away at the line.
        track.path.append({"seconds": time, "x": min(1.0, max(0.0, x)), "y": min(1.0, max(0.0, y))})
        while time - track.path[0]["seconds"] > 2 * MAX_TRACK_SECONDS:
            track.path.pop(0)
        if track.vehicle:
            self._check_passage(track, time)

    # Reading --------------------------------------------------------------

    def needs_reading(self, track):
        return not track.vehicle and (track.in_zone or self.settings.read_outside_zone)

    def add_read(self, track, time, text, confidence):
        """Count one OCR result and lock the plate once enough reads agree."""
        if not is_plate(text) or confidence < self.settings.ocr_confidence:
            return
        track.reads.append((text, confidence))
        groups = {}
        for read, score in track.reads:
            groups.setdefault(read, []).append(score)
        winner, scores = max(groups.items(), key=lambda g: (len(g[1]), sum(g[1]) / len(g[1])))
        track.text = winner
        share = len(scores) / len(track.reads)
        if len(scores) >= self.settings.min_votes and share >= self.settings.min_vote_share:
            self._lock(track, time, winner, sum(scores) / len(scores), len(scores))

    def _lock(self, track, time, plate, confidence, votes):
        key = lookalike_key(plate)
        for vehicle in self.vehicles:
            if lookalike_key(vehicle.plate) == key and abs(time - vehicle.last_seen) <= SAME_VEHICLE_SECONDS:
                track.vehicle, track.text = vehicle.id, vehicle.plate
                return
        vehicle = Vehicle(f"v{len(self.vehicles) + 1}", plate, time, time)
        self.vehicles.append(vehicle)
        track.vehicle = vehicle.id
        self._emit("plate_locked", time, vehicle, confidence=confidence, votes=votes,
                   total=len(track.reads), track=track.id)
        self._emit("payment_due", time + PAYMENT_DELAY_SECONDS, vehicle)
        self._check_passage(track, time)

    def _check_passage(self, track, time):
        vehicle = next(v for v in self.vehicles if v.id == track.vehicle)
        vehicle.last_seen = time
        if vehicle.passed or self.layout.line_y is None or len(track.path) < 4:
            return
        # Only the latest seconds count, so a slow approach is not held against it.
        evidence = self._crossing(track, vehicle, self.layout.line_y, time - MAX_TRACK_SECONDS)
        if evidence:
            vehicle.passed = True
            after_payment = vehicle.locked_at + PAYMENT_DELAY_SECONDS + 0.05
            self._emit("vehicle_passed", max(evidence["passed_at"], after_payment), vehicle, evidence=evidence)

    def _crossing(self, track, vehicle, line_y, since=-math.inf):
        points = [{**p, "plate_text": vehicle.plate} for p in track.path if p["seconds"] >= since]
        return detect_crossing([(p["seconds"], [p]) for p in points], line_y, self.layout.direction, vehicle.plate)

    # Leaving --------------------------------------------------------------

    def _report_missed_passage(self, track):
        """Say when a read vehicle never crossed the line, and which line would work."""
        vehicle = next(v for v in self.vehicles if v.id == track.vehicle)
        if vehicle.passed or vehicle.missed or self.layout.line_y is None:
            return
        vehicle.missed = True
        middle = round(sum(track.heights) / 2, 2) if track.heights else 0.0
        start = track.path[-1]["seconds"] - MAX_TRACK_SECONDS
        self._emit("passage_missed", max(track.last_seen, vehicle.locked_at + PAYMENT_DELAY_SECONDS + 0.05), vehicle,
                   suggested_line=middle if self._crossing(track, vehicle, middle, start) else None)

    def _drop_lost(self, time):
        lost = [t for t in self.tracks if time - t.last_seen > LOST_AFTER_SECONDS]
        self.tracks = [t for t in self.tracks if time - t.last_seen <= LOST_AFTER_SECONDS]
        for track in lost:
            self._report_departure(track)

    def _report_departure(self, track):
        if track.vehicle:
            self._report_missed_passage(track)
            return
        if (track.zone_samples < NO_READ_MIN_SAMPLES
                or track.zone_confidence < NO_READ_MIN_CONFIDENCE):
            return
        # A locked plate nearby in time is the same vehicle seen as two tracks.
        if any(track.zone_from - 2 <= v.last_seen and v.locked_at <= track.zone_until + 2 for v in self.vehicles):
            return
        self._events.append({"id": f"no_read-t{track.id}", "type": "no_read", "vehicle": None,
                             "plate": "", "time": track.zone_until})

    def finish(self):
        """End of video: every remaining plate has left."""
        for track in self.tracks:
            self._report_departure(track)
        self.tracks = []

    def reset(self):
        """Forget moving plates after a jump in time, keeping known vehicles."""
        self.tracks = []

    def _emit(self, kind, time, vehicle, **extra):
        self._events.append({"id": f"{kind}-{vehicle.id}", "type": kind, "vehicle": vehicle.id,
                             "plate": vehicle.plate, "time": time, **extra})

    def take_events(self):
        events, self._events = self._events, []
        return events
