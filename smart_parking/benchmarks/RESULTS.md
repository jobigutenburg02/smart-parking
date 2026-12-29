# Benchmark results

Written by `tools/benchmark.py`. Values are medians, with the lowest and highest run in brackets. No run was left out.

- CPU: AMD Ryzen 5 5600H with Radeon Graphics, 12 threads
- GPU: NVIDIA GeForce RTX 3050 Laptop GPU, 4096 MB
- Memory: 7.4 GB, system: Linux-6.18.58.1-microsoft-standard-WSL2-x86_64-with-glibc2.39
- Python 3.10.13, torch 2.14.1, ultralytics-opencv-headless 8.4.264, paddlepaddle 3.3.1, paddleocr 3.8.0, opencv-contrib-python 5.1.0.95, av 17.1.0, streamlit 1.65.0

**Terms**

- **Model inference FPS**: analyzed frames per second of model time (detection, text reading, tracking).
- **End-to-end processing FPS**: analyzed frames per second of waiting time, including decoding, queueing and preparing the overlay.
- **Video playback FPS**: the source rate the browser plays at. It does not depend on the models. The app analyzes only some frames, so processing FPS is not a claim that every frame of a 30 or 60 fps video is analyzed in real time.

## Original and current version

Clip: `synthetic_6_cars.mp4`, 31.2 s, 1280x720 at 30 fps, 6 vehicles. **Synthetic: made from still photos.**

**Model inference**

| Case | Runs | Average FPS | Median (ms) | P95 (ms) | Frames | Plates correct | Dropped |
|---|---|---|---|---|---|---|---|
| Original app | 3 | 6.3 (4.9 to 6.4) | 76 (72 to 113) | 329 (296 to 493) | 94 | 1 of 6 | 0 |
| New, full analysis, CPU | 3 | 12.9 (11.9 to 13.1) | 67 (67 to 71) | 144 (144 to 155) | 188 | 6 of 6 | 0 |
| New, full analysis, GPU | 3 | 22.3 (20.3 to 22.5) | 32 (31 to 35) | 121 (109 to 132) | 188 | 6 of 6 | 0 |
| New, full analysis, GPU, original sampling | 3 | 17.7 (17.4 to 20.7) | 38 (31 to 39) | 136 (107 to 153) | 94 | 6 of 6 | 0 |
| New, live, CPU | 3 | 13.4 (12.0 to 13.6) | 64 (63 to 72) | 144 (142 to 162) | 188 | 6 of 6 | 0 |
| New, live, GPU | 3 | 18.5 (18.1 to 19.9) | 47 (33 to 50) | 126 (113 to 129) | 188 | 6 of 6 | 0 |

**End to end**

| Case | Overlay ready (s) | of that, re-encoding (s) | Processing FPS | Video seconds per second | Peak memory (MB) |
|---|---|---|---|---|---|
| Original app | 49.2 (47.9 to 58.8) | 33.0 (31.6 to 37.6) | 1.9 (1.6 to 2.0) | 0.6 (0.5 to 0.7) | 1,373 (1,371 to 1,375) |
| New, full analysis, CPU | 14.7 (14.5 to 15.9) | 0.0 | 12.8 (11.8 to 13.0) | 2.1 (2.0 to 2.2) | 1,322 (1,321 to 1,324) |
| New, full analysis, GPU | 8.5 (8.5 to 9.9) | 0.0 | 22.0 (19.0 to 22.2) | 3.7 (3.2 to 3.7) | 1,915 (1,914 to 1,917) |
| New, full analysis, GPU, original sampling | 5.4 (4.6 to 5.6) | 0.0 | 17.3 (16.9 to 20.3) | 5.7 (5.6 to 6.7) | 1,916 (1,913 to 1,918) |
| New, live, CPU | 0.1 (0.1 to 0.2) |  |  |  | 1,321 (1,320 to 1,321) |
| New, live, GPU | 0.1 (0.1 to 0.2) |  |  |  | 1,917 (1,915 to 1,917) |

## Resolutions

Full analysis of the first 10.4 s of the same still-photo clip, 2 vehicles, scaled to each size. At 60 fps the app still analyzes 6 frames per second of video.

| Source video | Detector | Runs | Model inference FPS | Median (ms) | P95 (ms) | End-to-end processing FPS | Video seconds per second | Plates correct |
|---|---|---|---|---|---|---|---|---|
| 640x360 at 30 fps | CPU | 3 | 10.8 (7.7 to 13.3) | 81 (64 to 93) | 160 (135 to 326) | 10.7 (7.6 to 13.2) | 1.8 (1.3 to 2.2) | 2 of 2 |
| 640x360 at 30 fps | CUDA | 3 | 21.3 (20.9 to 25.0) | 30 (28 to 37) | 114 (106 to 137) | 21.0 (19.7 to 24.6) | 3.5 (3.3 to 4.1) | 2 of 2 |
| 1280x720 at 30 fps | CPU | 3 | 12.8 (10.1 to 13.5) | 69 (66 to 85) | 149 (141 to 163) | 12.5 (10.0 to 13.1) | 2.1 (1.7 to 2.2) | 2 of 2 |
| 1280x720 at 30 fps | CUDA | 3 | 21.7 (20.4 to 26.5) | 32 (28 to 40) | 108 (103 to 118) | 20.1 (18.6 to 25.4) | 3.3 (3.1 to 4.2) | 2 of 2 |
| 1920x1080 at 60 fps | CPU | 3 | 12.5 (12.0 to 13.0) | 71 (69 to 73) | 149 (140 to 151) | 12.3 (11.8 to 12.7) | 2.0 (1.9 to 2.1) | 2 of 2 |
| 1920x1080 at 60 fps | CUDA | 3 | 24.0 (17.3 to 24.3) | 34 (34 to 48) | 105 (104 to 135) | 22.6 (14.9 to 23.5) | 3.7 (2.5 to 3.9) | 2 of 2 |
| 3840x2160 at 30 fps | CPU | 3 | 11.2 (7.3 to 11.7) | 79 (74 to 117) | 160 (156 to 288) | 10.4 (7.1 to 11.2) | 1.7 (1.2 to 1.8) | 2 of 2 |
| 3840x2160 at 30 fps | CUDA | 3 | 15.4 (11.4 to 17.5) | 50 (45 to 67) | 134 (130 to 190) | 10.1 (7.9 to 14.8) | 1.7 (1.3 to 2.4) | 2 of 2 |

## How to read this

- Method: every run is a fresh process, and cases alternate.
- 42 runs were timed with the raw hardware counter, which nothing adjusts.
- Model loading is not included. It happens once, in the background, when the app starts.
- **Overlay ready** is the wait before results can be shown. Live mode needs only its first result. The other cases need the whole video.
- Live mode was measured at normal playback speed (1x) only, where it follows the video. It has no end-to-end speed of its own, and faster playback is not covered.
- The original app kept one plate per video by design, so it could not report all cars.
- The new cases analyze 6 frames per second and the original 3, except where noted.
- A wide range means other programs were using the laptop during a run.
- The synthetic clip moves clean, still photos across the picture. It has no motion blur, so it checks speed and tracking, not accuracy on real footage.
