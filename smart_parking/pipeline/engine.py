"""Run inference beside playback: one decoding thread, one inference thread.

Two modes share the same code:
* live      - stays a few seconds ahead of the playhead. Frames that can no
              longer be ready in time are dropped instead of piling up.
* analysis  - ignores the playhead and processes every sampled frame.
"""

import base64
from dataclasses import dataclass
from functools import partial
import logging
from queue import Empty, Full, Queue
from threading import Condition, Event, Thread

import cv2

from clock import elapsed as seconds_now
from pipeline.metrics import InferenceMetrics
from pipeline.tracking import PlateTracker
from pipeline.video import FrameReader, VideoError
from plate_lines import crop_plate
from plates import is_plate

log = logging.getLogger(__name__)

ABANDONED_AFTER_SECONDS = 150   # stop if the page stops asking for results
PAGE_GONE_SECONDS = 5           # time a lost connection has to come back
CATCH_UP_SECONDS = 0.5          # restart this far ahead after falling behind
SEEK_TOLERANCE_SECONDS = 1.0
MAX_READS_PER_FRAME = 2
ACTIVE_STATES = ("starting", "running", "waiting")


class Coverage:
    """Which parts of the video already have results."""

    def __init__(self):
        self._spans = []

    def add(self, start, end):
        spans = []
        for a, b in self._spans:
            if b < start - 1e-6 or a > end + 1e-6:
                spans.append((a, b))
            else:
                start, end = min(a, start), max(b, end)
        spans.append((start, end))
        self._spans = sorted(spans)

    def end_of(self, time):
        """Return where uncovered video starts, at or after the given time."""
        for a, b in self._spans:
            if a - 1e-6 <= time < b:
                return b
        return time

    def total(self):
        return sum(b - a for a, b in self._spans)


@dataclass(frozen=True)
class Job:
    frame: object
    step: float
    generation: int
    requested_at: float


class InferenceRun:
    """One pass of the models over one video."""

    def __init__(self, video, layout, settings, mode="live", detect=None, read=None, prepare=None,
                 page_open=None):
        if mode not in ("live", "analysis"):
            raise ValueError("Mode must be live or analysis.")
        self.video, self.layout, self.settings, self.mode = video, layout, settings, mode
        self.metrics = InferenceMetrics()
        self.tracker = PlateTracker(layout, settings, video.width, video.height)
        self._detect, self._read, self._prepare = detect, read, prepare
        self._describe = lambda: {}
        self._queue = Queue(maxsize=settings.queue_size)
        self._stop = Event()
        self._cond = Condition()
        self._state, self._error, self._warning = "idle", None, None
        self._coverage = Coverage()
        self._cursor = 0.0
        self._generation = 0
        self._in_flight = 0
        self._playhead, self._playing, self._playhead_at = 0.0, False, seconds_now()
        self._rate = 1.0
        self._last_contact = seconds_now()
        self._page_open = page_open or (lambda: True)
        self._page_seen = seconds_now()
        self._sequence = 0
        self._frames, self._crops, self._events = [], {}, []
        self._best_crop = {}
        self._threads = []

    # Control --------------------------------------------------------------

    def start(self):
        if self._threads:
            raise RuntimeError("This run was already started.")
        self._state = "starting"
        self._threads = [Thread(target=self._guard, args=(loop,), name=f"parking-{name}", daemon=True)
                         for name, loop in (("inference", self._infer_loop), ("decode", self._decode_loop))]
        for thread in self._threads:
            thread.start()

    def stop(self, timeout=5.0):
        """Stop both threads. Results so far stay available."""
        self._finish("stopped")
        for thread in self._threads:
            thread.join(timeout)
        return not self.alive

    @property
    def alive(self):
        return any(thread.is_alive() for thread in self._threads)

    @property
    def state(self):
        return self._state

    @property
    def active(self):
        return self._state in ACTIVE_STATES

    def _finish(self, state, error=None):
        with self._cond:
            if self._state in ACTIVE_STATES or self._state == "idle":
                self._state, self._error = state, error
            self._stop.set()
            self._cond.notify_all()
        self.metrics.end()

    def _guard(self, loop):
        try:
            loop()
        except (VideoError, FileNotFoundError) as error:
            log.error("Inference stopped: %s", error)
            self._finish("failed", str(error))
        except Exception as error:      # a worker failure must reach the page
            log.exception("Inference worker failed")
            self._finish("failed", f"{type(error).__name__}: {error}")

    # Playhead -------------------------------------------------------------

    def _playhead_now(self):
        if not self._playing:
            return self._playhead
        return min(self.video.duration, self._playhead + (seconds_now() - self._playhead_at) * self._rate)

    def set_playhead(self, seconds, playing, rate=1.0):
        """Tell live inference what the viewer is watching."""
        with self._cond:
            self._last_contact = seconds_now()
            jumped = abs(seconds - self._playhead_now()) > SEEK_TOLERANCE_SECONDS
            self._playhead, self._playing, self._playhead_at = seconds, playing, seconds_now()
            self._rate = rate
            if self.mode == "live" and jumped:
                self._cursor = self._coverage.end_of(seconds)
                self._generation += 1
            self._cond.notify_all()

    # Decoding -------------------------------------------------------------

    def _step(self):
        """Seconds between sampled frames, wider if the models need longer."""
        step = 1 / self.settings.sample_fps
        if self.mode == "live":
            step = max(step, self.metrics.recent_inference_ms() / 1000 * 1.1 * self._rate)
        return step

    def _abandoned(self):
        """Whether the page that started this run was closed, reloaded or lost."""
        now = seconds_now()
        if now - self._page_seen > 1 and self._page_open():
            self._page_seen = now
        return (now - self._page_seen > PAGE_GONE_SECONDS
                or now - self._last_contact > ABANDONED_AFTER_SECONDS)

    def _next_target(self):
        """Wait for the next time to decode. None means the video is covered."""
        end = self.video.duration - 0.5 / self.video.fps
        with self._cond:
            while not self._stop.is_set():
                if self._abandoned():
                    self._finish("stopped")
                    break
                step = self._step()
                if self.mode == "live":
                    now = self._playhead_now()
                    if self._playing and self._state != "starting" and self._cursor < now:
                        target = self._coverage.end_of(now)
                        if target == now:
                            target = min(self.video.duration, now + CATCH_UP_SECONDS)
                            self.metrics.add_dropped(int((target - self._cursor) * self.settings.sample_fps))
                        self._cursor = target
                    self._cursor = self._coverage.end_of(self._cursor)
                    ready = self._state != "starting" and self._cursor <= now + self.settings.lookahead_seconds
                else:
                    ready = self._state != "starting"
                if self._cursor >= end:
                    if self._in_flight == 0:
                        if self.mode == "analysis" or self._coverage.total() >= end:
                            return None
                        self._set_waiting(True)
                elif ready:
                    self._set_waiting(False)
                    target = self._cursor
                    self._cursor += step
                    self._in_flight += 1
                    return target, step, self._generation
                elif self._in_flight == 0 and self._state == "running":
                    self._set_waiting(True)
                self._cond.wait(0.05)
        return None

    def _set_waiting(self, waiting):
        if self._state in ("running", "waiting"):
            self._state = "waiting" if waiting else "running"

    def _decode_loop(self):
        with FrameReader(self.video.path) as reader:
            while (request := self._next_target()) is not None:
                target, step, generation = request
                requested_at = seconds_now()
                frame = reader.read(target)
                self.metrics.set_sampled_out(reader.passed_over)
                if frame is None:           # the stored duration was too long
                    if target < self.video.duration - 1:
                        self._warning = (f"The file ends early, at about {target:.0f} s of "
                                         f"{self.video.duration:.0f} s. It may be incomplete.")
                    with self._cond:
                        self._coverage.add(target, self.video.duration)
                        self._cursor = max(self._cursor, self.video.duration)
                        self._in_flight -= 1
                    continue
                with self._cond:
                    # A clip slower than the sample rate must not repeat frames.
                    if generation == self._generation:
                        self._cursor = max(self._cursor, frame.time + 0.5 / self.video.fps)
                self._put(Job(frame, step, generation, requested_at))
        if not self._stop.is_set():
            self.tracker.finish()
            self._publish_events()
            self._finish("completed")

    def _put(self, job):
        while not self._stop.is_set():
            try:
                self._queue.put(job, timeout=0.1)
                return
            except Full:
                continue

    # Inference ------------------------------------------------------------

    def _load_models(self):
        if self._detect is None or self._read is None:
            import vision

            device = self.settings.device
            self._detect = self._detect or partial(vision.find_plates, device=device)
            self._read = self._read or vision.recognize_plate_crop
            self._prepare = self._prepare or partial(vision.load_models, device)
            self._describe = partial(vision.describe_devices, device)
        if self._prepare:
            self._prepare()

    def _infer_loop(self):
        self._load_models()
        with self._cond:
            if self._state == "starting":
                self._state = "running"
            self._cond.notify_all()
        self.metrics.begin()
        while not self._stop.is_set():
            try:
                job = self._queue.get(timeout=0.1)
            except Empty:
                continue
            try:
                if self._is_current(job):
                    self._process(job)
            finally:
                with self._cond:
                    self._in_flight -= 1
                    self._cond.notify_all()

    def _is_current(self, job):
        with self._cond:
            if job.generation != self._generation:
                return False
            if self.mode == "live" and self._playing and job.frame.time < self._playhead_now() - 0.05:
                self.metrics.add_dropped(1)
                return False
        return True

    def _process(self, job):
        frame, settings = job.frame, self.settings
        started = seconds_now()
        detections = self._detect(frame.image, settings.detector_confidence, settings.image_size)
        detector_ms = (seconds_now() - started) * 1000
        tracks = self.tracker.update(frame.time, detections)
        waiting = [t for t in tracks if self.tracker.needs_reading(t)]
        waiting.sort(key=lambda t: (not t.in_zone, -(t.box[2] - t.box[0])))
        ocr_ms = []
        for track in waiting[:MAX_READS_PER_FRAME]:
            crop = crop_plate(frame.image, track.box)
            if crop is None:
                continue
            read_started = seconds_now()
            candidates = self._read(crop)
            ocr_ms.append((seconds_now() - read_started) * 1000)
            best = max(candidates, key=lambda c: c["confidence"], default={"text": "", "confidence": 0.0})
            self.tracker.add_read(track, frame.time, best["text"], best["confidence"])
            self._keep_crop(track, crop, best)
        inference_ms = (seconds_now() - started) * 1000
        self._publish_frame(frame.time, tracks)
        self._publish_events()
        with self._cond:
            self._coverage.add(frame.time - 0.5 / self.video.fps, frame.time + job.step)
        self.metrics.add_frame(frame.time, detector_ms, ocr_ms, inference_ms,
                               (seconds_now() - job.requested_at) * 1000)

    # Results --------------------------------------------------------------

    def _next_sequence(self):
        self._sequence += 1
        return self._sequence

    def _keep_crop(self, track, crop, best):
        """Keep the clearest crop of each plate for the live plate panel."""
        score = best["confidence"] if is_plate(best["text"]) else 0.0
        if track.id in self._best_crop and score <= self._best_crop[track.id]:
            return
        scale = min(4.0, 240 / crop.shape[1])
        if scale != 1:
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        ok, encoded = cv2.imencode(".jpg", crop, (cv2.IMWRITE_JPEG_QUALITY, 85))
        if ok:
            self._best_crop[track.id] = score
            with self._cond:
                self._crops[track.id] = {"n": self._next_sequence(), "text": best["text"],
                                         "confidence": round(best["confidence"], 3),
                                         "image": base64.b64encode(encoded).decode("ascii")}

    def _publish_frame(self, time, tracks):
        w, h = self.video.width, self.video.height
        boxes = [{"box": [round(v, 4) for v in (t.box[0] / w, t.box[1] / h, t.box[2] / w, t.box[3] / h)],
                  "track": t.id, "status": t.status, "text": t.text, "vehicle": t.vehicle,
                  "confidence": round(t.confidence, 3)} for t in tracks]
        with self._cond:
            self._frames.append({"n": self._next_sequence(), "time": round(time, 3), "boxes": boxes})

    def _publish_events(self):
        latest = max(0.0, self.video.duration - 0.05)
        for event in self.tracker.take_events():
            with self._cond:
                self._events.append({**event, "time": min(event["time"], latest), "n": self._next_sequence()})

    def results(self, since=0):
        """Return everything published after sequence number `since`."""
        with self._cond:
            self._last_contact = seconds_now()
            return {
                "frames": [f for f in self._frames if f["n"] > since],
                "crops": {str(k): c for k, c in self._crops.items() if c["n"] > since},
                "events": [e for e in self._events if e["n"] > since],
                "sequence": self._sequence,
            }

    @property
    def devices(self):
        """Hardware used by each model, or {} before the models are loaded."""
        return {} if self._state in ("idle", "starting") else self._describe()

    def event(self, event_id):
        with self._cond:
            return next((e for e in self._events if e["id"] == event_id), None)

    def status(self):
        with self._cond:
            return {"state": self._state, "error": self._error, "warning": self._warning, "mode": self.mode,
                    "progress": min(1.0, self._coverage.total() / self.video.duration)}
