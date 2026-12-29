from threading import Thread
from time import perf_counter, sleep

import pytest

from pipeline.metrics import InferenceMetrics, SystemMonitor


def test_nothing_measured_is_none_not_zero():
    summary = InferenceMetrics().summary()
    assert summary["processed"] == 0
    assert summary["current_fps"] is summary["average_fps"] is summary["capacity_fps"] is None
    assert summary["inference_ms"] == {"avg": None, "p50": None, "p95": None}


def test_summary_is_computed_from_the_recorded_frames():
    metrics = InferenceMetrics()
    metrics.begin()
    for i in range(20):
        metrics.add_frame(i / 6, 20.0, [40.0] if i % 10 == 0 else [], 20.0 + i, 100.0)
    metrics.add_dropped(3)
    metrics.set_sampled_out(80)
    sleep(0.25)
    metrics.end()
    summary = metrics.summary()
    assert (summary["processed"], summary["dropped"], summary["sampled_out"], summary["ocr_reads"]) == (20, 3, 80, 2)
    assert summary["inference_ms"]["avg"] == pytest.approx(29.5)
    assert summary["inference_ms"]["p95"] == pytest.approx(38.05)
    assert summary["end_to_end_ms"]["avg"] == 100
    assert summary["capacity_fps"] == pytest.approx(1000 / 29.5)
    assert summary["average_fps"] == pytest.approx(20 / summary["elapsed_s"])
    assert metrics.summary()["elapsed_s"] == summary["elapsed_s"]      # frozen after the run


def test_system_monitor_reads_plausible_values():
    monitor = SystemMonitor(interval=0)
    sum(i * i for i in range(400_000))
    reading = monitor.read()
    assert 0 <= reading["app_cpu_percent"] <= 100
    assert 10 < reading["app_ram_mb"] < reading["system_ram_total_mb"]
    assert reading["gpu_percent"] is None or 0 <= reading["gpu_percent"] <= 100


def test_system_cpu_is_right_when_every_reading_uses_a_new_thread():
    monitor, readings = SystemMonitor(interval=0), []
    for _ in range(3):
        end = perf_counter() + 0.4
        while perf_counter() < end:         # keep one core busy, so 0% would be wrong
            pass
        thread = Thread(target=lambda: readings.append(monitor.read()["system_cpu_percent"]))
        thread.start()
        thread.join()
    assert all(1 < value < 100 for value in readings), readings


def test_missing_gpu_is_reported_as_unavailable(monkeypatch):
    monkeypatch.setattr(SystemMonitor, "_open_gpu", staticmethod(lambda: None))
    reading = SystemMonitor(interval=0).read()
    assert reading["gpu_percent"] is reading["vram_used_mb"] is reading["gpu_name"] is None
