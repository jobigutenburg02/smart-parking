"""Compare the original analysis with the current pipeline on one clip.

    python tools/benchmark.py                     every case 3 times, then the report
    python tools/benchmark.py --resolutions       CPU and GPU at four resolutions, 3 times
    python tools/benchmark.py --case live-gpu     one case once
    python tools/benchmark.py --report            rebuild the report from saved runs

Every run uses a fresh process, so cases cannot affect each other. Times come from
time.monotonic_ns(). WSL can run that clock several percent slow, so each run also
records how far it was off, and the report says so. Results are added to benchmarks/results.jsonl, and the report is
benchmarks/RESULTS.md. Close other heavy programs first.
"""

import argparse
import json
from pathlib import Path
import resource
from statistics import median
import subprocess
import sys
import tempfile
from time import sleep

import av
import numpy as np

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT), str(PROJECT / "tools")]

from clock import elapsed, mark, timer_error                    # noqa: E402

OUTPUT = PROJECT / "benchmarks"
RESULTS = OUTPUT / "results.jsonl"
CASES = {   # name -> (label, mode, device, frames per second)
    "baseline": ("Original app", "baseline", "cpu", 3.0),
    "analysis-cpu": ("New, full analysis, CPU", "analysis", "cpu", 6.0),
    "analysis-gpu": ("New, full analysis, GPU", "analysis", "auto", 6.0),
    "analysis-gpu-3fps": ("New, full analysis, GPU, original sampling", "analysis", "auto", 3.0),
    "live-cpu": ("New, live, CPU", "live", "cpu", 6.0),
    "live-gpu": ("New, live, GPU", "live", "auto", 6.0),
}
ZONE = ((0.28, 0.42), (0.72, 0.42), (0.90, 0.94), (0.10, 0.94))     # the app's default zone
LINE_Y = 0.75
SIZES = ((640, 360, 30), (1280, 720, 30), (1920, 1080, 60), (3840, 2160, 30))
SIZE_SECONDS = 10.4     # the first two cars


def run_baseline(clip):
    import baseline_pipeline as old

    started = elapsed()
    old.load()
    loaded = elapsed()
    data = clip.read_bytes()
    samples = old.analyze_lane_samples(data)
    analyzed = elapsed()
    old.render_lane_preview(data, samples, ZONE, line_y=LINE_Y)
    rendered = elapsed()
    votes = {}
    for _, plates in samples:
        for plate in plates:
            if plate[4]:
                votes[plate[4]] = votes.get(plate[4], 0) + 1
    winner = max(votes, key=votes.get) if votes else None
    return {"load_s": loaded - started, "analysis_s": analyzed - loaded, "render_s": rendered - analyzed,
            "until_overlay_s": rendered - loaded, "frames": len(samples),
            "model_fps": 1000 / float(np.mean(old.model_ms)), "median_ms": float(np.percentile(old.model_ms, 50)),
            "p95_ms": float(np.percentile(old.model_ms, 95)), "pipeline_fps": len(samples) / (rendered - loaded),
            "plates": [winner] if winner else [], "dropped": 0}    # it kept one plate per video


def run_pipeline(clip, mode, device, sample_fps):
    from config import InferenceSettings
    from pipeline.engine import InferenceRun
    from pipeline.report import run_report
    from pipeline.tracking import LaneLayout
    from pipeline.video import probe

    video = probe(clip)
    run = InferenceRun(video, LaneLayout(ZONE, LINE_Y), InferenceSettings(device=device, sample_fps=sample_fps), mode)
    started = elapsed()
    run.start()
    while run.state == "starting":
        run.set_playhead(0.0, False)
        sleep(0.01)
    loaded = elapsed()
    first = None
    if mode == "live":              # play at normal speed once the first results are in
        while first is None and run.active:
            first = elapsed() - loaded if run.results()["frames"] else None
            sleep(0.005)
        begin, lead = elapsed(), []
        while (now := elapsed() - begin) < video.duration and run.active:
            run.set_playhead(now, True)
            newest = max((f["time"] for f in run.results()["frames"]), default=0.0)
            if 1 < now < video.duration - 4:
                lead.append(newest - now)
            sleep(0.2)
        run.stop()
    else:
        while run.active:
            run.results(1 << 60)
            sleep(0.01)
    finished = elapsed()
    report = run_report(run)
    if run.state == "failed":
        raise RuntimeError(run.status()["error"])
    metrics = report["metrics"]
    values = {"load_s": loaded - started, "until_overlay_s": first if mode == "live" else finished - loaded,
              "frames": metrics["processed"], "model_fps": metrics["capacity_fps"],
              "median_ms": metrics["inference_ms"]["p50"], "p95_ms": metrics["inference_ms"]["p95"], "end_to_end_ms": metrics["end_to_end_ms"]["avg"],
              "detector_ms": metrics["detector_ms"]["avg"], "ocr_ms": metrics["ocr_ms"]["avg"],
              "ocr_reads": metrics["ocr_reads"], "dropped": metrics["dropped"],
              "plates": [v["plate"] for v in report["vehicles"]], "devices": report["devices"]}
    if mode == "live":
        values["smallest_lead_s"] = min(lead, default=None)
    else:
        values["analysis_s"], values["render_s"] = finished - loaded, 0.0
        values["pipeline_fps"] = metrics["processed"] / (finished - loaded)
    return values


def run_case(name, clip, group):
    from pipeline.report import hardware
    from pipeline.video import probe

    _, mode, device, sample_fps = CASES[name]
    if device == "auto":
        import vision

        if vision.resolve_device() == "cpu":
            sys.exit(f"Skipped {name}: no usable GPU.")
    started = mark()
    values = run_baseline(clip) if mode == "baseline" else run_pipeline(clip, mode, device, sample_fps)
    video, truth_file = probe(clip), clip.with_suffix(".json")
    truth = [car["plate"] for car in json.loads(truth_file.read_text())] if truth_file.exists() else None
    if mode != "live":
        values["real_time"] = video.duration / values["until_overlay_s"]
    record = {"group": group, "case": name, "clip": clip.name, "clip_s": video.duration,
              "clip_format": f"{video.width}x{video.height} at {video.fps:g} fps", "sample_fps": sample_fps,
              "truth": truth, "timer": "monotonic_ns", "timer_error_percent": timer_error(started),
              "peak_memory_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
              **values, "hardware": hardware()}
    OUTPUT.mkdir(exist_ok=True)
    with RESULTS.open("a") as file:
        file.write(json.dumps(record) + "\n")
    found = f"{len(set(record['plates']) & set(truth))}/{len(truth)}" if truth else len(record["plates"])
    print(f"{name}: overlay ready after {record['until_overlay_s']:.1f} s, model {record['model_fps']:.1f} fps, "
          f"median {record['median_ms']:.0f} ms, P95 {record['p95_ms']:.0f} ms, "
          f"plates {found}, dropped {record['dropped']}")


def number(value, digits=1):
    return "" if value is None else f"{value:,.{digits}f}"


def spread(runs, key, digits=1):
    """Median, with the lowest and highest run when they differ."""
    values = [r[key] for r in runs if r.get(key) is not None]
    if not values:
        return ""
    low, middle, high = (number(v, digits) for v in (min(values), median(values), max(values)))
    return middle if low == high else f"{middle} ({low} to {high})"


def plates_read(runs):
    correct = sorted(len(set(r["plates"]) & set(r["truth"])) for r in runs if r["truth"])
    if not correct:
        return ""
    low, high = correct[0], correct[-1]
    return (f"{low}" if low == high else f"{low} to {high}") + f" of {len(set(runs[0]['truth']))}"


def timer_notes(records):
    """Say which clock timed the runs, and whether it could be trusted."""
    raw = sum("timer" not in r for r in records)
    off = [abs(r["timer_error_percent"]) for r in records if r.get("timer_error_percent") is not None]
    notes = []
    if raw:
        notes.append(f"- {raw} runs were timed with the raw hardware counter, which nothing adjusts.")
    if len(records) > raw:
        notes.append(f"- {len(records) - raw} runs were timed with `time.monotonic_ns()`. Compared with the hardware "
                     f"counter it was off by at most {max(off, default=0):.1f}%.")
    if off and max(off) > 1:
        notes.append("- **More than 1% is a clock fault. Repeat those runs before using them.**")
    return notes


def write_report():
    if not RESULTS.exists():
        sys.exit("There are no saved runs yet.")
    records = [json.loads(line) for line in RESULTS.read_text().splitlines()]
    main_runs = [r for r in records if r["group"] == "cases"]
    sizes = [r for r in records if r["group"] == "resolutions"]
    latest = (main_runs or records)[-1]
    hardware = latest["hardware"]
    lines = [
        "# Benchmark results", "",
        "Written by `tools/benchmark.py`. Values are medians, with the lowest and highest run in brackets. "
        "No run was left out.", "",
        f"- CPU: {hardware['cpu']}, {hardware['cpu_threads']} threads",
        f"- GPU: {hardware['gpu'] or 'none'}" + (f", {hardware['gpu_memory_mb']} MB" if hardware["gpu_memory_mb"] else ""),
        f"- Memory: {hardware['ram_gb']} GB, system: {hardware['system']}",
        f"- Python {hardware['python']}, " + ", ".join(f"{k} {v}" for k, v in hardware["packages"].items() if v), "",
    ]
    lines += [
        "**Terms**", "",
        "- **Model inference FPS**: analyzed frames per second of model time (detection, text reading, tracking).",
        "- **End-to-end processing FPS**: analyzed frames per second of waiting time, including decoding, queueing "
        "and preparing the overlay.",
        "- **Video playback FPS**: the source rate the browser plays at. It does not depend on the models. The app "
        "analyzes only some frames, so processing FPS is not a claim that every frame of a 30 or 60 fps video is "
        "analyzed in real time.", "",
    ]
    if main_runs:
        vehicles = f", {len(set(latest['truth']))} vehicles" if latest["truth"] else ""
        kind = " **Synthetic: made from still photos.**" if latest["clip"].startswith("synthetic") else ""
        lines += [
            "## Original and current version", "",
            f"Clip: `{latest['clip']}`, {latest['clip_s']:.1f} s, {latest['clip_format']}{vehicles}.{kind}", "",
            "**Model inference**", "",
            "| Case | Runs | Average FPS | Median (ms) | P95 (ms) | Frames | Plates correct | Dropped |",
            "|---|---|---|---|---|---|---|---|",
        ]
        cases = [(label, runs) for name, (label, *_) in CASES.items()
                 if (runs := [r for r in main_runs if r["case"] == name])]
        for label, runs in cases:
            lines.append(f"| {label} | {len(runs)} | {spread(runs, 'model_fps')} | {spread(runs, 'median_ms', 0)} | "
                         f"{spread(runs, 'p95_ms', 0)} | {spread(runs, 'frames', 0)} | {plates_read(runs)} | "
                         f"{spread(runs, 'dropped', 0)} |")
        lines += ["", "**End to end**", "",
                  "| Case | Overlay ready (s) | of that, re-encoding (s) | Processing FPS | Video seconds per second | Peak memory (MB) |",
                  "|---|---|---|---|---|---|"]
        for label, runs in cases:
            lines.append(f"| {label} | {spread(runs, 'until_overlay_s')} | {spread(runs, 'render_s')} | "
                         f"{spread(runs, 'pipeline_fps')} | {spread(runs, 'real_time')} | {spread(runs, 'peak_memory_mb', 0)} |")
    if sizes:
        lines += ["", "## Resolutions", "",
                  f"Full analysis of the first {sizes[-1]['clip_s']:.1f} s of the same still-photo clip, "
                  f"{len(set(sizes[-1]['truth']))} vehicles, scaled to each size. At 60 fps the app still analyzes "
                  f"{sizes[-1]['sample_fps']:g} frames per second of video.", "",
                  "| Source video | Detector | Runs | Model inference FPS | Median (ms) | P95 (ms) | "
                  "End-to-end processing FPS | Video seconds per second | Plates correct |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for width, height, fps in SIZES:
            for case, device in (("analysis-cpu", "CPU"), ("analysis-gpu", "CUDA")):
                runs = [r for r in sizes if r["case"] == case and r["clip"] == size_name(width, height, fps)]
                if runs:
                    lines.append(f"| {width}x{height} at {fps} fps | {device} | {len(runs)} | {spread(runs, 'model_fps')} | "
                                 f"{spread(runs, 'median_ms', 0)} | {spread(runs, 'p95_ms', 0)} | {spread(runs, 'pipeline_fps')} | "
                                 f"{spread(runs, 'real_time')} | {plates_read(runs)} |")
    lines += [
        "", "## How to read this", "",
        "- Method: every run is a fresh process, and cases alternate.",
        *timer_notes(records),
        "- Model loading is not included. It happens once, in the background, when the app starts.",
        "- **Overlay ready** is the wait before results can be shown. Live mode needs only its first result. "
        "The other cases need the whole video.",
        "- Live mode was measured at normal playback speed (1x) only, where it follows the video. It has no end-to-end "
        "speed of its own, and faster playback is not covered.",
        "- The original app kept one plate per video by design, so it could not report all cars.",
        "- The new cases analyze 6 frames per second and the original 3, except where noted.",
        "- A wide range means other programs were using the laptop during a run.",
        "- The synthetic clip moves clean, still photos across the picture. It has no motion blur, so it checks speed "
        "and tracking, not accuracy on real footage.", "",
    ]
    (OUTPUT / "RESULTS.md").write_text("\n".join(lines))
    print(f"Wrote {OUTPUT / 'RESULTS.md'}")


def size_name(width, height, fps):
    return f"{width}x{height}_{fps}fps.mp4"


def run_resolutions(clip, repeat):
    """Scale the start of the clip to several sizes and analyze each on CPU and GPU."""
    import cv2

    from pipeline.video import FrameReader

    truth = json.loads(clip.with_suffix(".json").read_text())
    with tempfile.TemporaryDirectory() as folder:
        for width, height, fps in SIZES:
            target = Path(folder) / size_name(width, height, fps)
            with FrameReader(clip) as reader, av.open(str(target), "w") as output:
                stream = output.add_stream("libx264", rate=fps)
                stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
                stream.options = {"crf": "18", "preset": "ultrafast"}
                source = reader.read(0)
                for i in range(round(SIZE_SECONDS * fps)):
                    while source.time < i / fps - 0.5 / reader.fps:
                        source = reader.read(source.time)
                    image = cv2.resize(source.image, (width, height), interpolation=cv2.INTER_LINEAR)
                    for packet in stream.encode(av.VideoFrame.from_ndarray(image, format="bgr24")):
                        output.mux(packet)
                for packet in stream.encode():
                    output.mux(packet)
            target.with_suffix(".json").write_text(json.dumps([car for car in truth if car["to"] <= SIZE_SECONDS]))
        for _ in range(repeat):
            for size in SIZES:
                for case in ("analysis-cpu", "analysis-gpu"):
                    subprocess.run([sys.executable, __file__, "--case", case, "--group", "resolutions",
                                    "--clip", str(Path(folder) / size_name(*size))], check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--clip", type=Path, default=PROJECT / "samples" / "synthetic_6_cars.mp4")
    parser.add_argument("--case", choices=CASES)
    parser.add_argument("--group", choices=("cases", "resolutions"), default="cases", help=argparse.SUPPRESS)
    parser.add_argument("--resolutions", action="store_true")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--report", action="store_true")
    options = parser.parse_args()
    if options.report:
        return write_report()
    if not options.clip.is_file():
        sys.exit(f"{options.clip} was not found. Run tools/make_test_clip.py first, or pass --clip.")
    if options.case:
        return run_case(options.case, options.clip.resolve(), options.group)
    if options.resolutions:
        run_resolutions(options.clip.resolve(), options.repeat)
        return write_report()
    for _ in range(options.repeat):
        for name in CASES:
            subprocess.run([sys.executable, __file__, "--case", name, "--clip", str(options.clip)], check=False)
    write_report()


if __name__ == "__main__":
    main()
