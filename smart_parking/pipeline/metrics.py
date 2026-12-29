"""Measurements taken while a video is analyzed. Nothing here is estimated.

Inference latency is the time the models and tracking spend on one frame.
End-to-end latency also includes decoding and waiting in the queue: from the
moment a frame is requested until its result is ready to display.
"""

from collections import deque
import os
from threading import Lock

import numpy as np
import psutil

from clock import elapsed as seconds, mark, timer_error

CURRENT_WINDOW_SECONDS = 3.0
FRAME_FIELDS = ("video_time_s", "detector_ms", "ocr_ms", "ocr_reads", "inference_ms", "end_to_end_ms")


def _stats(values):
    if not values:
        return {"avg": None, "p50": None, "p95": None}
    p50, p95 = np.percentile(values, (50, 95))
    return {"avg": float(np.mean(values)), "p50": float(p50), "p95": float(p95)}


class InferenceMetrics:
    """Collect per-frame timings from the pipeline threads."""

    def __init__(self):
        self._lock = Lock()
        self._rows = []             # one tuple per analyzed frame, see FRAME_FIELDS
        self._ocr = []              # one entry per OCR call, ms
        self._finished = deque(maxlen=600)
        self._started = self._ended = self._mark = self._timer_error = None
        self._dropped = 0           # sampled frames given up to keep pace
        self._sampled_out = 0       # frames skipped by the sampling setting

    def begin(self):
        with self._lock:
            self._started, self._mark = seconds(), mark()

    def end(self):
        with self._lock:
            if self._started and not self._ended:
                self._ended, self._timer_error = seconds(), timer_error(self._mark)

    def add_frame(self, video_time, detector_ms, ocr_ms, inference_ms, end_to_end_ms):
        with self._lock:
            self._rows.append((round(video_time, 3), detector_ms, sum(ocr_ms), len(ocr_ms),
                               inference_ms, end_to_end_ms))
            self._ocr.extend(ocr_ms)
            self._finished.append(seconds())

    def add_dropped(self, count):
        with self._lock:
            self._dropped += count

    def set_sampled_out(self, count):
        with self._lock:
            self._sampled_out = count

    def recent_inference_ms(self, count=12):
        with self._lock:
            recent = [row[4] for row in self._rows[-count:]]
        return sum(recent) / len(recent) if recent else 0.0

    def rows(self, last=None):
        with self._lock:
            return list(self._rows if last is None else self._rows[-last:])

    def summary(self):
        """Return current values. Anything not measured yet is None."""
        with self._lock:
            now = self._ended or seconds()
            recent = sum(now - t <= CURRENT_WINDOW_SECONDS for t in self._finished)
            elapsed = now - self._started if self._started else 0.0
            window = min(CURRENT_WINDOW_SECONDS, elapsed)
            count = len(self._rows)
            columns = list(zip(*self._rows)) or [()] * len(FRAME_FIELDS)
            busy = sum(columns[4]) / 1000
            return {
                "processed": count,
                "sampled_out": self._sampled_out,
                "dropped": self._dropped,
                "elapsed_s": elapsed,
                # How far the timer itself ran off, in percent. None if unknown.
                "timer_error_percent": self._timer_error if self._ended or not self._mark else timer_error(self._mark),
                "inference_total_s": busy,
                "current_fps": recent / window if count and window > 0.2 else None,
                "average_fps": count / elapsed if count and elapsed else None,
                # What the models could sustain if they never had to wait.
                "capacity_fps": count / busy if busy else None,
                "inference_ms": _stats(columns[4]),
                "end_to_end_ms": _stats(columns[5]),
                "detector_ms": _stats(columns[1]),
                "ocr_ms": _stats(self._ocr),
                "ocr_reads": len(self._ocr),
            }


class SystemMonitor:
    """Read CPU, memory and GPU use. Unavailable values are None, not zero."""

    def __init__(self, interval=1.0):
        self._lock = Lock()
        self._interval = interval
        self._process = psutil.Process()
        self._cores = os.cpu_count() or 1
        self._gpu = self._open_gpu()
        self._last = None
        self._read_at = 0.0
        self._process.cpu_percent()     # the first call only sets a starting point
        self._cpu_times = psutil.cpu_times()

    @staticmethod
    def _open_gpu():
        try:
            import pynvml

            pynvml.nvmlInit()
            return pynvml, pynvml.nvmlDeviceGetHandleByIndex(0)
        except Exception:       # no NVIDIA GPU or driver
            return None

    def _system_cpu(self):
        """CPU use since the last reading. psutil.cpu_percent() keeps its state
        per thread, and Streamlit runs each page update on a new one."""
        before, now = self._cpu_times, psutil.cpu_times()
        total = sum(now) - sum(before)
        if total <= 0:
            return None
        self._cpu_times = now
        idle = now.idle - before.idle + getattr(now, "iowait", 0) - getattr(before, "iowait", 0)
        return min(100.0, max(0.0, 100 * (1 - idle / total)))

    def _read_gpu(self):
        values = {"gpu_percent": None, "vram_used_mb": None, "vram_total_mb": None, "gpu_name": None}
        if self._gpu is None:
            return values
        nvml, handle = self._gpu
        for name, read in (
            ("gpu_name", lambda: nvml.nvmlDeviceGetName(handle)),
            ("gpu_percent", lambda: float(nvml.nvmlDeviceGetUtilizationRates(handle).gpu)),
            ("vram_used_mb", lambda: nvml.nvmlDeviceGetMemoryInfo(handle).used / 2**20),
            ("vram_total_mb", lambda: nvml.nvmlDeviceGetMemoryInfo(handle).total / 2**20),
        ):
            try:
                values[name] = read()
            except nvml.NVMLError:
                pass
        return values

    def read(self):
        """Return a reading at most `interval` old."""
        with self._lock:
            now = seconds()
            if self._last and now - self._read_at < self._interval:
                return self._last
            memory = psutil.virtual_memory()
            self._last = {
                "read_at": round(now, 2),
                "app_cpu_percent": self._process.cpu_percent() / self._cores,
                "system_cpu_percent": self._system_cpu(),
                "app_ram_mb": self._process.memory_info().rss / 2**20,
                "system_ram_used_mb": (memory.total - memory.available) / 2**20,
                "system_ram_total_mb": memory.total / 2**20,
                **self._read_gpu(),
            }
            self._read_at = now
            return self._last
