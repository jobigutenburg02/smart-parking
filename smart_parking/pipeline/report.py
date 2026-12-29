"""Describe the machine and one finished run, for downloads and benchmarks."""

import csv
from dataclasses import asdict
import importlib.metadata
import io
import os
from pathlib import Path
import platform

import psutil

from clock import timestamp

from pipeline.metrics import FRAME_FIELDS, SystemMonitor

PACKAGES = ("torch", "ultralytics-opencv-headless", "paddlepaddle", "paddleocr", "opencv-contrib-python",
            "av", "streamlit")


def _cpu_name():
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "Unknown"


def hardware():
    gpu = SystemMonitor().read()
    versions = {}
    for package in PACKAGES:
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = None
    return {
        "cpu": _cpu_name(), "cpu_threads": os.cpu_count(),
        "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
        "gpu": gpu["gpu_name"], "gpu_memory_mb": gpu["vram_total_mb"] and round(gpu["vram_total_mb"]),
        "system": platform.platform(), "python": platform.python_version(), "packages": versions,
    }


def run_report(run, playback=()):
    """Return everything measured in a run as plain data."""
    video = run.video
    events = run.results()["events"]
    return {
        "created_at_utc": timestamp(),
        "deployment": "Local simulation with a recorded video. Not an edge device.",
        "video": {"name": video.name, "width": video.width, "height": video.height, "fps": video.fps,
                  "duration_s": video.duration, "codec": video.codec, "sha256": video.digest},
        "mode": run.mode, "state": run.state, "devices": run.devices,
        "settings": asdict(run.settings), "metrics": run.metrics.summary(),
        "video_covered": run.status()["progress"],
        "average_playback_fps": sum(playback) / len(playback) if playback else None,
        "vehicles": [{"plate": e["plate"], "time_s": e["time"], "confidence": e["confidence"],
                      "votes": e["votes"], "reads": e["total"]} for e in events if e["type"] == "plate_locked"],
        "unread_vehicles": sum(e["type"] == "no_read" for e in events),
        "hardware": hardware(),
    }


def frames_csv(run):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(FRAME_FIELDS)
    writer.writerows([round(v, 3) for v in row] for row in run.metrics.rows())
    return output.getvalue()
