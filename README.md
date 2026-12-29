# Smart Parking: number plate recognition for parking lanes

A local web app that reads number plates from recorded lane videos and runs a complete parking workflow: entry, fee, simulated payment, barrier and exit. It follows several vehicles through one video, draws the results in sync with playback and measures its own performance.

![Dashboard while a vehicle leaves](docs/images/dashboard.png)

> **Scope.** This is a locally tested, video-driven simulation of an edge camera. It has not been deployed on an ESP32, Raspberry Pi, Jetson or any other device. Payments and the barrier are simulated.

## Demo

One car at the entry lane, then at the exit lane. The recording shows the real app at normal speed.

[![Demo: a car enters and gets a ticket, then its plate is matched at the exit](docs/images/demo.webp)](docs/media/demo.mp4)

[Watch it as a video](docs/media/demo.mp4)

1. **Entry:** the plate is read several times. After three equal reads it is accepted, and a parking ticket opens.
2. **Exit:** the plate is matched to the open ticket. The fee is Rs 0, because the first 10 minutes are free.
3. **Passage check:** in this run the passage line was set too low for the camera, and the plate did not cross it. The app therefore does not record the exit. It says so in the lane log and suggests a better height.

Both runs use the same 6-second clip of a real car. The payment is simulated, and the barrier in the picture was filmed: the app does not control it.

## The problem

A parking lane has to recognize each vehicle once, reliably, while it keeps moving. One frame is not enough: plates are small, blurred or partly hidden, and a single wrong character opens a session for the wrong vehicle. The results also have to arrive in time to act on them.

This project handles that by following each plate across frames, letting several reads vote on its text, and keeping inference ahead of the video without building up a backlog.

## Features

**Video and inference**
- Reads tilted plates and plates with two lines, such as those on motorcycles.
- Plays local clips and uploads (`mp4`, `m4v`, `mov`, `webm`, `mkv`, `avi`), including rotated phone video. Formats the browser cannot play are converted once.
- Starts and stops inference independently of playback.
- **Live mode** is meant for normal playback speed. It stays a few seconds ahead of the playhead and drops frames that would arrive too late. **Full analysis** processes every sampled frame.
- Uses an NVIDIA GPU when available and continues on the CPU if the GPU fails.

**Parking workflow**
- Entry and exit lanes, tickets, fees, simulated payments, barrier state and a SQLite history.
- Records an exit only when the tracked plate crosses the passage line. A vehicle that leaves without paying is flagged for review and not counted as revenue.
- Matches look-alike characters (`5243LBW` finds `S243LBW`) only when exactly one open session fits.

**Dashboard**
- Live plate crop, receipt, recent activity, vehicle list with jump-to-moment, and lane log.
- Monitoring zone and passage line drawn directly on the video and remembered for each clip.
- Performance panel with throughput, latency, dropped frames, CPU, memory and GPU use. Values that cannot be measured are shown as unavailable.
- Downloads: sessions, plate reads, exit events, run statistics and per-frame timings.

| Performance panel | Zone editor |
|---|---|
| ![Performance panel](docs/images/performance.png) | ![Zone editor](docs/images/zone-editor.png) |

## Architecture

```mermaid
flowchart LR
  subgraph Browser
    player["Player<br/>original video + canvas overlay"]
    panels["Dashboard and<br/>performance panels"]
  end
  subgraph App["Streamlit app (Python)"]
    ui["ui/<br/>page state, controls"]
    lane["lane_controller.py<br/>events to records"]
    domain["sessions, billing, payments,<br/>barrier, exit_workflow"]
    db[("SQLite")]
  end
  subgraph Pipeline["pipeline/"]
    engine["engine.py<br/>decode thread + inference thread"]
    tracking["tracking.py<br/>tracks, votes, passage"]
    metrics["metrics.py"]
  end
  models["vision.py<br/>YOLOv8n + PP-OCRv5"]

  player -- "playhead, commands, events reached" --> ui
  ui -- "new results only" --> player
  ui -- "records and measurements" --> panels
  ui --> engine
  engine --> models
  engine --> tracking
  engine --> metrics
  ui --> lane --> domain --> db
```

The browser plays the original file and draws the overlay from a timeline of results. Nothing is re-encoded, and boxes match the picture because they are looked up by video time. An event, such as a recognized plate, changes the parking records only when playback reaches that moment.

| Folder or file | Responsibility |
|---|---|
| `smart_parking/pipeline/` | Decoding, two-thread engine, tracking and voting, metrics, run reports |
| `smart_parking/vision.py`, `plate_lines.py` | Model loading, device choice, detection, leveling and text reading |
| `smart_parking/clock.py` | The only code that reads a system clock: UTC for records, monotonic time for durations |
| `smart_parking/audit.py` | Permanent history of quotes and clock warnings |
| `smart_parking/lane_controller.py` | Turns lane events into sessions, payments and exits, each at most once |
| `smart_parking/ui/`, `components/` | Streamlit page and the three browser components |
| `smart_parking/tools/` | Test clip builder, benchmark, prediction checks |
| `smart_parking/tests/` | Automated tests, using real video files and stand-in models |

## Inference pipeline

```mermaid
flowchart LR
  A["Decode<br/>real timestamps"] --> B{"Sampled<br/>frame?"}
  B -- no --> A
  B -- yes --> Q[["Bounded queue<br/>4 frames"]]
  Q --> L{"Too late<br/>to show?"}
  L -- "yes, live mode" --> X["Drop and count"]
  L -- no --> D["Detect plates<br/>YOLOv8n, 640 px"]
  D --> T["Match to tracks<br/>position + speed"]
  T --> Z{"In the zone and<br/>not yet accepted?"}
  Z -- yes --> S["Level the crop,<br/>cut out 1 or 2 rows"]
  S --> O["Read text<br/>PP-OCRv5 mobile"]
  O --> V["Vote<br/>3 equal reads, 60% share"]
  Z -- no --> R["Results timeline"]
  V --> R
```

- **Sampling:** 6 frames per video second by default. In live mode the step widens if the models need longer.
- **Selective reading:** text is read only for plates in the zone, and stops once a plate is accepted. The six-car test clip needs 24 reads for 188 analyzed frames.
- **Voting:** a plate is accepted after 3 equal reads that make up at least 60% of its readable results. Unreadable frames do not count against it.
- **Exit check:** the plate must be seen at least twice before and twice after the passage line, on a continuous path.

## Models

| Task | Model | Notes |
|---|---|---|
| Plate detection | YOLOv8n, fine-tuned for one class | 10 epochs on 10% of the training images at 416 px, used at 640 px |
| Text reading | PaddleOCR `en_PP-OCRv5_mobile_rec` | Pretrained, not modified, bundled for offline use |

Training data: [License Plate Recognition v6](https://universe.roboflow.com/roboflow-universe-projects/license-plate-recognition-rxg4e/dataset/6) from Roboflow Universe, 10,125 images, CC BY 4.0.

### Accuracy

| Test | First version | Current |
|---|---|---|
| Single-line plates, 39 photos, exactly right | 26 (67%) | **34 (87%)** |
| Two-line plates, 19 photos, exactly right | 0 (0%) | **13 (68%)** |

Both columns use the same 58 plates, drawn at random from the test photos and at least 60 pixels wide. An AI assistant labelled them from enlarged crops before any model was run. **The labels are AI-generated and have not been independently verified by a person.** Another 14 were blurred, covered or ambiguous and were left out. The list is in `tools/plate_truth.json` and has not changed. The samples are small: the 95% confidence ranges are 73 to 94% for single-line and 46 to 85% for two-line plates.

**Where plates were lost.** Detection was not the main problem: it found 54 of the 58. Even with the dataset's own plate boxes, the text model read only 27 of 39 single-line plates and none of the two-line ones. It expects one level line of text, so tilted plates lost characters and two-line plates could not work.

**What was changed.** Each crop is now leveled, and its rows of text are cut out and read separately. This was developed on 75 other plates from the validation photos, never on the test photos. Four-corner perspective correction was also tried. It was slightly worse (35 instead of 36 of 43 single-line, 24 instead of 27 of 29 two-line), because plate corners are often blurred or cut off.

| Other tests | Result |
|---|---|
| Detector on the 1,020 test photos, 640 px | precision 0.889, recall 0.756, mAP50 0.872, mAP50-95 0.478 |
| Six-car test clip, made from still photos | 6 of 6 plates right |
| One real clip, one car, 720x1280 | plate right, entry and exit recorded |

The last two rows show that the workflow works. They are far too small to say anything about accuracy, so use the 58-plate results for that.

**What still goes wrong** (11 of the 58 plates):

| Error | Plates | Examples |
|---|---|---|
| Plate not detected | 4 | Steeply tilted or unusual plates |
| Look-alike character | 3 | `51G51332` read as `51651332`, `52Z79752` as `52279752` |
| Extra character | 2 | `59P183738` read as `T59P183738` |
| Other misread | 2 | `YUR678S` read as `FUR6783` |

Six of these misreads scored above the 0.70 confidence limit, so confidence alone does not reveal them.

**What the app does about it**

- A plate is accepted only after three equal reads. This filters random errors, but not a character that is misread the same way every time.
- At the exit, look-alike characters are tolerated when only one open session fits.
- A vehicle whose plate cannot be read is logged as "no read".
- The **Manual desk** is the fallback: type a plate for entry or exit, read it from photos, or send a wrong or stuck session to review. A wrong plate on an open session cannot be edited. Send it to review and enter the right one.

## Performance

Three different speeds matter, and they should not be mixed up:

| Term | Meaning | Here |
|---|---|---|
| **Video playback FPS** | Frames per second the browser shows | The source rate, 30 fps for the main clip. Playback does not wait for the models |
| **Model inference FPS** | Analyzed frames per second of model time: detection, text reading and tracking | 22.3 on CUDA, 12.9 on CPU |
| **End-to-end processing FPS** | Analyzed frames per second of waiting time, including decoding and queueing | 22.0 on CUDA, 12.8 on CPU |

The app does **not** run the models on every frame. It analyzes 6 frames per second of video and moves the boxes smoothly in between. That is why it keeps up with 30 and 60 fps videos **at normal playback speed**. Analyzing every frame would need 30 or 60 fps of processing, which this laptop does not reach.

**Setup.** AMD Ryzen 5 5600H (12 threads), NVIDIA RTX 3050 Laptop GPU (4 GB), 7.4 GB of memory available to WSL2, Ubuntu 24.04. Main clip: 31.2 seconds, 1280x720, 30 fps, six vehicles, 188 frames analyzed. **The clip is synthetic: still photos moved across the picture**, without motion blur, so it measures speed and tracking, not accuracy on real footage. Values are medians of three runs, each in a fresh process, timed with the raw hardware clock.

**Model inference** on the six-vehicle still-photo clip:

| | Average FPS | Median | P95 | Plates read |
|---|---|---|---|---|
| Original version, CPU | 6.3 | 76 ms | 329 ms | 1 of 6, one per video by design |
| Full analysis, CPU | 12.9 | 67 ms | 144 ms | 6 of 6 |
| Full analysis, CUDA | **22.3** | **32 ms** | **121 ms** | 6 of 6 |
| Live, CPU | 13.4 | 64 ms | 144 ms | 6 of 6, no dropped frames |
| Live, CUDA | 18.5 | 47 ms | 126 ms | 6 of 6, no dropped frames |

**End to end** on the same clip, from starting inference to a finished overlay:

| | Wait before the overlay appears | Processing FPS (analyzed frames) | Video seconds per second |
|---|---|---|---|
| Original version, CPU | 49.2 s, of which 33.0 s re-encoding | 1.9 | 0.6 |
| Full analysis, CPU | 14.7 s | 12.8 | 2.1 |
| Full analysis, CUDA | **8.5 s** | 22.0 | 3.7 |
| Live, CPU or CUDA | **0.1 s** | 6, set by the video | 1 |

**Playback speed.** All live figures above are for normal speed (1x). The player also offers 1.5x and 2x, but the models then have less time per second of video, and reliable results are **not** claimed. The same clip, live mode:

| Playback | Runs | Cars read | Exits recorded |
|---|---|---|---|
| 1x, CUDA or CPU | 3 each, from the benchmark | 6 of 6 in every run | Not counted there. 6 of 6 in 2 further CUDA runs |
| 2x, CUDA | 5 | 6 of 6, but up to 25% fewer frames analyzed. One separate browser run read 5 of 6 | 6 of 6 |
| 2x, CPU | 4 | 5 to 6 of 6 | 4 to 6 of 6 |

Use normal speed or full analysis when every vehicle counts. Full analysis does not depend on the playback speed.

**Resolutions**, full analysis of the first 10.4 seconds (two vehicles) of the same still-photo clip:

| Source video | End-to-end processing FPS, CPU | End-to-end processing FPS, CUDA |
|---|---|---|
| 640x360, plays at 30 fps | 10.7 | 21.0 |
| 1280x720, plays at 30 fps | 12.5 | 20.1 |
| 1920x1080, plays at 60 fps | 12.3 | 22.6 |
| 3840x2160, plays at 30 fps | 10.4 | 10.1, limited by decoding |

Model loading is not included: it takes roughly 10 to 60 seconds, once, in the background. The first start after installing took more than a minute. All runs, ranges and software versions are in [RESULTS.md](smart_parking/benchmarks/RESULTS.md).

**What made the difference**

| Bottleneck | How it was found | Fix |
|---|---|---|
| Whole video re-encoded to add boxes, 33 s | Profiling the original code | Overlay drawn in the browser, which receives the original file unchanged |
| Detector fixed to the CPU | Timing each stage | CUDA with automatic CPU fallback |
| Text reading about 3 times slower inside the app than alone | Comparing app and standalone timings | OpenMP limits apply per thread, so OCR now has one dedicated thread. oneDNN turned on |
| Inference paused about 0.2 s after every page update | Timing garbage collection | Forced collection turned off, model objects excluded |
| Slow page while models load | Timing page load with and without file watching | File watching off, models loaded after the first page |

Speed did not change the predictions: `tools/check_parity.py` found the same plates on CPU and CUDA in 163 images, and the same text with and without oneDNN on 60 plates.

## Reliability

[VALIDATION.md](docs/VALIDATION.md) lists every concern from the project audit with its fix, test, result and remaining limitation. Highlights:

- Two lanes acting at the same moment cannot duplicate a session or charge a ticket twice.
- A failing GPU is replaced by the CPU in the middle of a video without losing a frame.
- Records are stored in UTC and shown in India time. Fees use only the stored times, so a restart does not change them. See [Time and billing](#time-and-billing).
- Repeated uploads keep exactly one pair of worker threads, and closing the page stops them.
- A 5-minute clip, made by repeating the six-car clip ten times, is analyzed in 75 seconds on CUDA. All 60 passes are read and exit, and memory stays flat.

## Time and billing

**Clocks**

| Purpose | Source |
|---|---|
| Entry, exit, payment and all other records | System time in UTC, stored with its offset, such as `2026-12-28T18:28:00+00:00` |
| Length of a stay | Difference between two stored UTC times, never a running timer |
| Model speed, latency and other durations inside the app | `time.monotonic_ns()`, never stored |
| Receipts, activity, log and header clock | Stored UTC converted once to `Asia/Kolkata`. Change it with `PARKING_TIMEZONE` |

A time that is missing, malformed or has no time zone is refused, not guessed. If the system clock jumps by more than 5 seconds while the app is running, for example after sleep, vehicles inside at that moment are still billed by the stored times, but the lane log says "Check the fee".

**Pricing policy**

- The stay is rounded up to whole minutes.
- The first 10 minutes are free.
- After that, every started hour costs Rs 5. There is no daily maximum.
- The fee is set when the plate is read at the exit. Reading the plate again before payment refreshes it. A paid ticket is never charged again.
- Staying longer after payment costs nothing extra.

| Stay | Fee |
|---|---|
| 10 min 0 s | Rs 0 |
| 10 min 1 s | Rs 5 |
| 23:58 to 00:12 | Rs 5 |
| 1 h 10 min 1 s | Rs 10 |

**Four moments at the exit**

| Moment | Stored in | Decides the fee? |
|---|---|---|
| Plate recognized | `anpr_events.created_at_utc` | No |
| Quote made, directly after recognition | `billing_audit.occurred_at_utc` | **Yes.** Billed stay = stored entry time to this moment |
| Payment completed | `payments.created_at_utc` | No. It charges the existing quote |
| Exit line crossed | `parking_sessions.exit_time_utc` | No. The duration on the receipt ends here, so it can be longer than the billed stay |

For recorded videos these are the moments the app processes them, not the times when the video was filmed.

**What protects a charge**

- **Retries:** "Retry payment" charges the original quote. Checking and saving a payment happen in one locked database transaction (`BEGIN IMMEDIATE`), so two lanes or repeated clicks cannot charge twice.
- **Unpaid quotes:** only a new reading of the same plate at the exit, or a new quote at the Manual desk, can change one. The log then says, for example, "Fee updated from Rs 5 to Rs 15". Other vehicles, unreadable plates, the entry lane and repeated events cannot.
- **Clock jumps:** the warning names the plate and is saved for every vehicle inside when the jump is noticed. It is shown on the receipt, over the video, in the lane log, in the activity list and in the billing history, also after a page refresh or a restart.
- **Busy database:** an event that cannot be saved is shown as an error and tried again, in order. Nothing is charged until it is saved.

**Billing history**

The table `billing_audit` records every quote (time, session, plate, previous and new fee, source) and every clock warning (session, plate, size of the jump, time it was noticed, details). It is shown under **Billing history** and can be downloaded under **Reports**.

- Entries can only be added. The database refuses to change or delete them.
- Each event has its own key, so a repeated event adds nothing.
- The history never decides a fee, and payments do not use it. If an entry cannot be written, the quote and the payment still go through, and the entry waits in a small outbox file next to the database (`parking-outbox.db`). It is saved together with the quote in one transaction, so it is not lost if the app is killed, and it moves to the history as soon as that works. The file only exists after such a failure.

**Upgrading older records**

A database from an earlier version is upgraded when the app starts. The app first writes a checked copy to a `backups` folder next to the database, then adds the new table. Existing tables and rows are not touched. If anything fails, the database stays as it was, parking and payments keep working, and the upgrade is tried again. Quotes made before the upgrade are not listed, because their times were never stored.

## Getting started

Requirements:

- 64-bit Linux on an Intel or AMD processor, or WSL2 on Windows. It was developed on Ubuntu 24.04 in WSL2.
- [uv](https://docs.astral.sh/uv/). It downloads Python 3.10 if you do not have it.
- About 7 GB of disk space, plus about the same again for uv's download cache.
- An NVIDIA GPU is optional. Only the driver is needed, because the CUDA libraries come with PyTorch.
- Two system libraries for OpenCV, which desktop systems usually have already:

```bash
sudo apt install libgl1 libglib2.0-0
```

Install the Python packages from the project folder:

```bash
uv venv --python 3.10 .venv
uv pip install -r requirements.txt --override overrides.txt
```

The override file matters: two dependencies each ask for a different OpenCV package, and installing both breaks one of them.

Both models are included, so nothing else is downloaded and the app also works offline. No environment variables are required.

Start the app:

```bash
cd smart_parking && ../.venv/bin/python -m streamlit run app.py
```

Then open http://localhost:8501. To keep experiments away from your records, put `PARKING_DB_PATH=data/demo.db` before the command. Other settings are listed in [DEPLOYMENT.md](smart_parking/DEPLOYMENT.md).

### Try it with a recorded video

1. Copy clips into `smart_parking/samples/`, or use **Upload** in the app. No sample clip is included. To build the six-car clip used here, download the [dataset](https://universe.roboflow.com/roboflow-universe-projects/license-plate-recognition-rxg4e/dataset/6) in YOLOv8 format, so that `smart_parking/data/plate_detector/test/images` exists, and run `../.venv/bin/python tools/make_test_clip.py` from `smart_parking/`.
2. Choose **Entry**, pick the clip, press **Start inference** and then **Play**. Each vehicle gets a session.
3. Switch to **Exit** and run it again. The receipt changes from unpaid to paid, and the exit is recorded at the passage line.
4. If plates miss the zone, press **Edit zone** and drag it over their path.

Plates should be at least about 80 pixels wide while they are in the zone.

### Tested environments

| | Tested | Not tested |
|---|---|---|
| Installation | These steps in an empty environment on the development laptop: no cached packages, empty home folder, then run without internet | Another computer, native Linux, Linux without the two system libraries |
| Browser | Chrome 159, Edge 159 and Firefox 162 on Windows: playback, live overlay, receipt, zone editor, upload | Safari, phones and tablets |
| Hardware | One laptop, with and without its GPU | Other GPUs, ARM processors, edge devices |

### Tests and benchmarks

Run these from `smart_parking/` with the project's Python:

| Command | Purpose | Needs |
|---|---|---|
| `python -m pytest -q` | 213 tests: decoding, tracking, reading, threads, records, billing, clocks, history, upgrade, page | nothing extra |
| `python tools/benchmark.py` | Compares the original and current versions, about 10 minutes | test clip |
| `python tools/benchmark.py --resolutions` | CPU and CUDA at four resolutions, about 7 minutes | test clip |
| `python tools/check_parity.py` | Fast settings against original settings | dataset, GPU |
| `python evaluate_detector.py` | Detector precision, recall and mAP | dataset |
| `python tools/evaluate_reading.py` | Reading accuracy on 58 labelled plates | dataset |

**Method.** Each benchmark case runs in a fresh process, three times, in rotation. Live mode is tested in real time against a simulated playhead. The published runs were timed with the raw hardware counter. New runs use `time.monotonic_ns()` and record how far it was off, because WSL can run it several percent slow. Every run is kept, including slow ones. The original algorithm is preserved in `tools/baseline_pipeline.py` so the comparison can be repeated.

## Known limitations

- **Reading is not perfect.** From one photo, about 1 in 8 single-line and 1 in 3 two-line plates are wrong. Voting over several frames helps, but it cannot fix a character that is misread the same way every time.
- **One direction per lane.** Each run is either an entry or an exit lane. A video showing both directions needs two runs.
- **Real footage is barely tested.** One real clip with one car works from entry to exit. The benchmark clip is made from still photos and has no motion blur.
- **The detector is lightly trained.** It has seen 10% of its training set.
- **Small plates are hard to read.** Aim for at least 80 pixels of width in the zone.
- **Live mode is not reliable above normal playback speed.** At 2x it missed cars on the CPU, and once on the GPU. See [Performance](#performance).
- **CPU-only live mode has less headroom.** It needs about half of the available speed, so other heavy programs can make it drop frames.
- **One user at a time.** All sessions share one detector, and videos are held in memory while they play.
- Tested on one laptop with WSL2. See [Tested environments](#tested-environments).

## Possible next steps

- Train the detector on the full dataset, and measure the gain with the scripts above.
- Fine-tune the text model on plates, to separate look-alikes such as `G` and `6`.
- Collect real lane clips with known plates, and report accuracy for whole vehicles instead of single photos.
- Export both models to ONNX and test them on an actual edge device.

## Licenses

This project is licensed under the [GNU Affero General Public License, version 3](LICENSE) (AGPL-3.0). If you change the app and let others use your version over a network, you must offer them its source code.

The license follows from the detector. It uses [Ultralytics](https://github.com/ultralytics/ultralytics), which is AGPL-3.0. Ultralytics states that trained models are covered too, and that a project using them must be open source under AGPL-3.0 or have an Enterprise license.

Some included parts come from others and keep their own terms:

- The text model is licensed under [Apache-2.0](smart_parking/models/ocr/LICENSE).
- The dataset photos in the screenshots and the plate texts read from them need attribution under CC BY 4.0. The detector was trained on the same dataset.

All third-party components are listed in [THIRD_PARTY.md](THIRD_PARTY.md).

Copyright (C) 2026 Johan Biju George