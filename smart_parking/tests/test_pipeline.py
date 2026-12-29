"""Pipeline tests with real video files and simple stand-in models."""

from fractions import Fraction
import json
import shutil
import subprocess
import threading
import time

import av
import numpy as np
import pytest

from config import InferenceSettings
from pipeline.engine import Coverage, InferenceRun
from pipeline.report import frames_csv, run_report
from pipeline.tracking import LaneLayout, PlateTracker
from pipeline.video import FrameReader, VideoError, browser_copy, plays_in_browser, probe, store_upload

LAYOUT = LaneLayout(((0.1, 0.4), (0.9, 0.4), (0.9, 0.95), (0.1, 0.95)), 0.7, "Toward bottom")
PLATES = {0: "AAA1111", 1: "BBB2222", 2: "CCC3333"}     # by colour channel
W, H = 320, 180
TICKS = 30000


def make_video(path, cars=(0, 1), fps=30, seconds=2.0, gap=1.2, size=(W, H), codec="libx264", times=None):
    """Each car is a coloured block that drives down the frame."""
    with av.open(str(path), "w") as output:
        stream = output.add_stream(codec, rate=Fraction(fps).limit_denominator(1001))
        stream.width, stream.height, stream.pix_fmt = *size, "yuv420p"
        stream.codec_context.time_base = stream.time_base = Fraction(1, TICKS)
        total = round(len(cars) * (seconds + gap) * fps)
        stamps = times or [i / fps for i in range(total)]
        for t in stamps:
            image = np.zeros((size[1], size[0], 3), np.uint8)
            index, local = divmod(t, seconds + gap)
            if index < len(cars) and local < seconds:
                y = int((0.05 + 0.85 * local / seconds) * size[1])
                image[y:y + 18, 130:190, cars[int(index)]] = 255
            frame = av.VideoFrame.from_ndarray(image, format="bgr24")
            frame.pts, frame.time_base = round(t * TICKS), Fraction(1, TICKS)
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)
    return path


def detect(image, confidence, image_size):
    mask = image.max(axis=2) > 120
    if mask.sum() < 200:
        return []
    ys, xs = np.nonzero(mask)
    return [(float(xs.min()), float(ys.min()), float(xs.max() + 1), float(ys.max() + 1), 0.9)]


def read(crop):
    return [{"text": PLATES[int(crop.reshape(-1, 3).mean(axis=0).argmax())], "confidence": 0.95}]


def run_for(path, mode="analysis", settings=None, **models):
    models = {"detect": detect, "read": read, "prepare": lambda: None, **models}
    return InferenceRun(probe(path), LAYOUT, settings or InferenceSettings(), mode, **models)


def wait(condition, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def plates(run):
    return [e["plate"] for e in run.results()["events"] if e["type"] == "plate_locked"]


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return make_video(tmp_path_factory.mktemp("video") / "two.mp4")


# Reading files ------------------------------------------------------------

def test_probe_reports_real_properties(clip):
    video = probe(clip)
    assert (video.width, video.height, round(video.fps), video.codec) == (W, H, 30, "h264")
    assert video.duration == pytest.approx(6.4, abs=0.1)


@pytest.mark.parametrize("content", [b"", b"not a video at all" * 50])
def test_unusable_files_give_a_clear_error(tmp_path, content):
    path = tmp_path / "bad.mp4"
    path.write_bytes(content)
    with pytest.raises(VideoError):
        probe(path)


def test_truncated_file_is_rejected_or_still_finishes(tmp_path, clip):
    path = tmp_path / "cut.mp4"
    path.write_bytes(clip.read_bytes()[: clip.stat().st_size // 2])
    try:
        run = run_for(path)
    except VideoError:
        return
    run.start()
    assert wait(lambda: not run.active)


def test_file_that_ends_early_finishes_with_a_warning(clip):
    import dataclasses

    run = run_for(clip)
    run.video = dataclasses.replace(run.video, duration=20.0)
    run.start()
    assert wait(lambda: run.state == "completed")
    assert "ends early" in run.status()["warning"] and plates(run) == ["AAA1111", "BBB2222"]


def test_damaged_middle_does_not_crash_the_run(tmp_path, clip):
    data = bytearray(clip.read_bytes())
    for i in range(len(data) // 3, len(data) // 3 + 400):
        data[i] ^= 0xFF
    path = tmp_path / "damaged.mp4"
    path.write_bytes(data)
    try:
        run = run_for(path)
    except VideoError:
        return
    run.start()
    assert wait(lambda: not run.active) and run.state in ("completed", "failed")


def test_uploads_are_checked_and_stored_once(tmp_path, clip):
    first = store_upload(clip.read_bytes(), "a.mp4", tmp_path)
    assert store_upload(clip.read_bytes(), "b.mp4", tmp_path) == first
    with pytest.raises(VideoError, match="not supported"):
        store_upload(b"x", "notes.txt", tmp_path)


def test_seeking_returns_the_frame_at_that_time(clip):
    with FrameReader(clip) as reader:
        for target in (5.0, 1.0, 1.5, 6.0, 0.0):
            assert reader.read(target).time == pytest.approx(target, abs=0.02)
        assert reader.read(60) is None


def test_variable_frame_rate_uses_real_timestamps(tmp_path):
    times = [i / 30 for i in range(30)] + [1 + i / 10 for i in range(20)]
    path = make_video(tmp_path / "vfr.mp4", cars=(0,), seconds=3.0, gap=0.5, times=times)
    with FrameReader(path) as reader:
        assert reader.read(2.0).time == pytest.approx(2.0, abs=0.06)


def test_phone_rotation_is_applied(tmp_path, clip):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is needed to write rotation metadata")
    path = tmp_path / "phone.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-display_rotation:v:0", "90", "-i", str(clip),
                    "-c", "copy", str(path)], check=True)
    video = probe(path)
    assert (video.width, video.height) == (H, W)
    with FrameReader(path) as turned, FrameReader(clip) as original:
        assert np.array_equal(turned.read(1).image, np.rot90(original.read(1).image))


def test_unsupported_codec_is_converted_for_the_browser(tmp_path):
    path = make_video(tmp_path / "old.avi", cars=(0,), codec="mpeg4")
    video = probe(path)
    assert not plays_in_browser(video)
    copy = probe(browser_copy(video, tmp_path / "cache"))
    assert plays_in_browser(copy) and copy.duration == pytest.approx(video.duration, abs=0.15)


# Tracking -----------------------------------------------------------------

def test_two_plates_side_by_side_stay_separate():
    tracker = PlateTracker(LAYOUT, InferenceSettings(), 1000, 1000)
    for i in range(8):
        t, y = i / 6, 450 + i * 40
        tracks = tracker.update(t, [(250, y, 350, y + 30, 0.9), (650, y + 5, 750, y + 35, 0.9)])
        for track in tracks:
            if tracker.needs_reading(track):
                tracker.add_read(track, t, "LEFT111" if track.center[0] < 500 else "RIGHT22", 0.9)
    locked = [e["plate"] for e in tracker.take_events() if e["type"] == "plate_locked"]
    assert sorted(locked) == ["LEFT111", "RIGHT22"]


def test_disagreeing_reads_do_not_lock():
    tracker = PlateTracker(LAYOUT, InferenceSettings(), 1000, 1000)
    for i, text in enumerate(["ABC1231", "ABC1232", "ABC1233", "ABC1234", "ABC1231"]):
        track = tracker.update(i / 6, [(450, 500 + i * 10, 550, 530 + i * 10, 0.9)])[0]
        tracker.add_read(track, i / 6, text, 0.95)
    assert not tracker.take_events()


def test_words_on_a_vehicle_are_not_plates():
    tracker = PlateTracker(LAYOUT, InferenceSettings(), 1000, 1000)
    for i in range(6):
        track = tracker.update(i / 6, [(400, 450 + 20 * i, 600, 520 + 20 * i, 0.9)])[0]
        tracker.add_read(track, i / 6, "APPLES", 0.95)
    assert not track.vehicle and not tracker.take_events()


def test_weak_or_partial_reads_are_not_votes():
    tracker = PlateTracker(LAYOUT, InferenceSettings(), 1000, 1000)
    track = tracker.update(0, [(450, 500, 550, 530, 0.9)])[0]
    for text, score in (("AB1", 0.99), ("ABC1234", 0.4), ("ABC1234", 0.9), ("ABC1234", 0.9)):
        tracker.add_read(track, 0, text, score)
    assert track.reads == [("ABC1234", 0.9)] * 2 and not track.vehicle


def drive(path, line_y=0.7, fps=6):
    """Follow one plate along (x, y) points and return the lane events."""
    layout = LaneLayout(LAYOUT.zone, line_y, "Toward bottom")
    tracker = PlateTracker(layout, InferenceSettings(), 1000, 1000)
    for i, (x, y) in enumerate(path):
        x, y = x * 1000, y * 1000
        for track in tracker.update(i / fps, [(x - 50, y - 15, x + 50, y + 15, 0.9)]):
            if tracker.needs_reading(track):
                tracker.add_read(track, i / fps, "ABC1234", 0.95)
    tracker.finish()
    return {e["type"]: e for e in tracker.take_events()}


def test_slow_vehicle_still_counts_as_leaving():
    path = [(0.5, 0.45 + 0.4 * i / 72) for i in range(73)]        # 12 seconds
    assert "vehicle_passed" in drive(path)


def test_vehicle_that_turns_out_of_the_zone_at_the_line_still_leaves():
    straight = [(0.5, 0.45 + 0.22 * i / 12) for i in range(12)]
    turning = [(0.5 - 0.09 * i, 0.67 + 0.018 * i) for i in range(6)]
    assert not LAYOUT.contains(*turning[-1])
    assert "vehicle_passed" in drive(straight + turning)


def test_plate_hidden_inside_the_zone_still_leaves():
    """Followed up to the zone, seen once inside, hidden, then seen past the line."""
    path = [(0.5, 0.28 + 0.075 * i) for i in range(9)]
    layout = LaneLayout(LAYOUT.zone, 0.7, "Toward bottom")
    assert sum(layout.contains(x, y) and y < 0.685 for i, (x, y) in enumerate(path) if i not in (3, 4, 5)) == 1
    tracker = PlateTracker(layout, InferenceSettings(), 1000, 1000)
    for i, (x, y) in enumerate(path):
        boxes = [] if i in (3, 4, 5) else [(x * 1000 - 50, y * 1000 - 15, x * 1000 + 50, y * 1000 + 15, 0.9)]
        for track in tracker.update(i / 6, boxes):
            if tracker.needs_reading(track):
                tracker.add_read(track, i / 6, "ABC1234", 0.95)
    events = tracker.take_events()
    assert len({event["vehicle"] for event in events}) == 1
    assert "vehicle_passed" in [event["type"] for event in events]


def test_long_gap_is_still_not_one_crossing():
    from passage_detection import validate_crossing

    points = [{"seconds": s, "x": 0.5, "y": y, "plate_text": "ABC1234"}
              for s, y in ((0, 0.4), (0.2, 0.45), (1.6, 0.85), (1.8, 0.9))]
    assert not validate_crossing({"plate_text": "ABC1234", "line_y": 0.7, "direction": "Toward bottom",
                                  "opened_at": 0, "passed_at": 1.8, "observations": points}, "ABC1234")


def test_vehicle_driving_the_other_way_is_not_an_exit():
    path = [(0.5, 0.9 - 0.4 * i / 12) for i in range(13)]
    assert "vehicle_passed" not in drive(path)


def test_ids_and_reads_stay_with_their_vehicle_when_paths_cross():
    """Two plates swap sides. Each must keep its own track and its own text."""
    tracker = PlateTracker(LaneLayout(((0, 0), (1, 0), (1, 1), (0, 1))), InferenceSettings(min_votes=6), 1000, 1000)
    owners = {}
    for i in range(14):
        t, a, b = i / 6, (200 + 45 * i, 300 + 30 * i), (800 - 45 * i, 380 + 30 * i)
        boxes = [(x - 40, y - 12, x + 40, y + 12, 0.9) for x, y in (a, b)]
        for track in tracker.update(t, boxes):
            owner = "FIRST11" if abs(track.center[0] - a[0]) < 1 and abs(track.center[1] - a[1]) < 1 else "SECOND2"
            owners.setdefault(track.id, set()).add(owner)
            if tracker.needs_reading(track):
                tracker.add_read(track, t, owner, 0.95)
    assert len(owners) == 2 and all(len(names) == 1 for names in owners.values()), owners
    assert sorted(e["plate"] for e in tracker.take_events() if e["type"] == "plate_locked") == ["FIRST11", "SECOND2"]


def test_returning_vehicle_keeps_or_renews_its_identity():
    tracker = PlateTracker(LAYOUT, InferenceSettings(), 1000, 1000)
    for start in (0.0, 4.0, 30.0):          # back after 3 s, then after a long absence
        for i in range(6):
            t, y = start + i / 6, 450 + 20 * i
            for track in tracker.update(t, [(450, y, 550, y + 30, 0.9)]):
                if tracker.needs_reading(track):
                    tracker.add_read(track, t, "ABC1234", 0.95)
    assert [v.id for v in tracker.vehicles] == ["v1", "v2"]


def test_vehicle_that_stops_before_the_line_is_reported_with_a_working_line():
    path = [(0.5, 0.45 + 0.2 * i / 14) for i in range(15)]
    events = drive(path)
    assert "vehicle_passed" not in events
    suggested = events["passage_missed"]["suggested_line"]
    assert 0.5 < suggested < 0.6 and "vehicle_passed" in drive(path, suggested)


# Running ------------------------------------------------------------------

def test_analysis_finds_every_car_in_order_and_ends_cleanly(clip):
    run = run_for(clip)
    run.start()
    assert wait(lambda: run.state == "completed")
    events = run.results()["events"]
    assert plates(run) == ["AAA1111", "BBB2222"]
    assert sum(e["type"] == "vehicle_passed" for e in events) == 2
    for vehicle in ("v1", "v2"):
        order = [e["type"] for e in sorted(events, key=lambda e: e["time"]) if e["vehicle"] == vehicle]
        assert order == ["plate_locked", "payment_due", "vehicle_passed"]
    summary = run.metrics.summary()
    assert summary["dropped"] == 0
    # 192 frames at 30 fps: every one was either analyzed or skipped by sampling.
    assert summary["processed"] + summary["sampled_out"] == pytest.approx(192, abs=5)
    assert run.stop() and not run.alive


def test_run_report_and_timings_can_be_exported(clip):
    run = run_for(clip)
    run.start()
    assert wait(lambda: run.state == "completed")
    report = json.loads(json.dumps(run_report(run, [29.0, 31.0])))
    assert [v["plate"] for v in report["vehicles"]] == ["AAA1111", "BBB2222"]
    assert report["average_playback_fps"] == 30 and "Not an edge device" in report["deployment"]
    lines = frames_csv(run).splitlines()
    assert lines[0].startswith("video_time_s,") and len(lines) == report["metrics"]["processed"] + 1


def test_results_are_delivered_incrementally(clip):
    run = run_for(clip)
    run.start()
    assert wait(lambda: run.state == "completed")
    everything = run.results()
    middle = everything["sequence"] // 2
    later = run.results(middle)
    assert all(f["n"] > middle for f in later["frames"])
    assert run.results(everything["sequence"])["frames"] == []


def test_unreadable_car_is_reported_once(clip):
    run = run_for(clip, read=lambda crop: [])
    run.start()
    assert wait(lambda: run.state == "completed")
    assert [e["type"] for e in run.results()["events"]] == ["no_read", "no_read"]


def test_live_mode_waits_at_the_lookahead_while_paused(clip):
    settings = InferenceSettings(lookahead_seconds=1.0)
    run = run_for(clip, "live", settings)
    run.start()
    assert wait(lambda: run.state == "waiting")
    assert max(f["time"] for f in run.results()["frames"]) <= 1.3
    run.set_playhead(4.0, False)
    assert wait(lambda: any(f["time"] > 4 for f in run.results()["frames"]))
    assert not any(1.5 < f["time"] < 3.9 for f in run.results()["frames"])
    assert run.stop() and run.state == "stopped"


def play(run, seconds, start=0.0):
    begin = time.monotonic()
    while (t := time.monotonic() - begin) < seconds:
        run.set_playhead(start + t, True)
        time.sleep(0.1)


def test_slow_models_drop_frames_instead_of_falling_behind(clip):
    def slow(*args):
        time.sleep(0.35)
        return detect(*args)

    run = run_for(clip, "live", InferenceSettings(sample_fps=10, lookahead_seconds=1.0), detect=slow)
    run.start()
    wait(lambda: run.state != "starting")
    play(run, 4.0)
    newest = max(f["time"] for f in run.results()["frames"])
    assert newest > 3.5                               # still level with playback
    assert run.metrics.summary()["processed"] < 20    # far fewer than the 40 sampled
    assert run.stop()


def test_detector_device_setting_reaches_the_model(clip, monkeypatch):
    import vision

    used = []
    monkeypatch.setattr(vision, "load_models", lambda device: used.append(device))
    monkeypatch.setattr(vision, "find_plates", lambda image, c, s, device: used.append(device) or [])
    run = InferenceRun(probe(clip), LAYOUT, InferenceSettings(device="cpu"), "analysis")
    run.start()
    assert wait(lambda: run.state == "completed")
    assert set(used) == {"cpu"} and run.devices["detector"] == "CPU"


def test_model_failure_is_reported_and_threads_end(clip):
    def broken(*_):
        raise RuntimeError("model file missing")

    run = run_for(clip, detect=broken)
    run.start()
    assert wait(lambda: run.state == "failed")
    assert "model file missing" in run.status()["error"]
    assert wait(lambda: not run.alive)


def test_run_stops_itself_when_the_page_is_gone(clip, monkeypatch):
    monkeypatch.setattr("pipeline.engine.ABANDONED_AFTER_SECONDS", 0.5)
    run = run_for(clip, "live", InferenceSettings(lookahead_seconds=0.5))
    run.start()                                 # and then nobody asks for results
    assert wait(lambda: not run.alive, 5) and run.state == "stopped"


@pytest.mark.parametrize("mode", ["live", "analysis"])
def test_run_stops_soon_after_its_page_is_closed(clip, monkeypatch, mode):
    monkeypatch.setattr("pipeline.engine.PAGE_GONE_SECONDS", 1.2)
    open_page = [True]

    def slow(*args):
        time.sleep(0.15)
        return detect(*args)

    run = run_for(clip, mode, detect=slow, page_open=lambda: open_page[0])
    run.start()
    time.sleep(2.0)
    assert run.active                           # a connected page keeps it going
    open_page[0] = False
    assert wait(lambda: not run.alive, 4) and run.state == "stopped"


def test_repeated_runs_leave_no_threads_behind(clip):
    before = threading.active_count()
    for _ in range(5):
        run = run_for(clip, "live")
        run.start()
        time.sleep(0.05)
        assert run.stop()
    assert threading.active_count() == before


def test_coverage_merges_and_finds_gaps():
    coverage = Coverage()
    coverage.add(0, 1), coverage.add(2, 3), coverage.add(1, 1.5)
    assert coverage.end_of(0.2) == 1.5 and coverage.end_of(1.7) == 1.7 and coverage.end_of(2) == 3
    coverage.add(1.5, 2)
    assert coverage.end_of(0) == 3 and coverage.total() == 3
