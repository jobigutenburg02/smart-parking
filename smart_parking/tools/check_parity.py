"""Check that the fast settings give the same predictions as the original ones.

Original: detector on the CPU, OCR without oneDNN. Fast: detector on the GPU,
OCR with oneDNN. Uses the dataset's test photos and frames from the test clip.
"""

import argparse
from pathlib import Path
import sys

import cv2

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

import vision                                                   # noqa: E402
from plate_lines import crop_plate                              # noqa: E402
from pipeline.video import FrameReader                          # noqa: E402

THRESHOLD, MARGIN = 0.20, 0.01


def images(clip, photos):
    files = sorted((PROJECT / "data" / "plate_detector" / "test" / "images").glob("*.jpg"))
    for file in files[:: max(1, len(files) // photos)][:photos]:
        yield cv2.imread(str(file))
    with FrameReader(clip) as reader:
        seconds = 0.0
        while (frame := reader.read(seconds)) is not None:
            yield frame.image
            seconds = frame.time + 0.5


def overlap(a, b):
    """Intersection over union of two boxes."""
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return 0.0
    shared = width * height
    return shared / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - shared)


def read_text(engine, crop):
    data = vision.run_ocr(engine, crop)[0].json
    data = data.get("res", data)
    return data["rec_text"], float(data["rec_score"])


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--clip", type=Path, default=PROJECT / "samples" / "synthetic_6_cars.mp4")
    parser.add_argument("--photos", type=int, default=100)
    parser.add_argument("--reads", type=int, default=60)
    options = parser.parse_args()

    if vision.resolve_device() == "cpu":
        sys.exit("No usable GPU was found, so there is nothing to compare.")
    pictures = list(images(options.clip, options.photos))
    # Search slightly below the app's 0.20 threshold: rounding can put the same
    # plate at 0.199 on one device and 0.201 on the other.
    slow, fast = ([vision.find_plates(p, THRESHOLD - MARGIN, 640, device) for p in pictures]
                  for device in ("cpu", "auto"))
    missing = [box for a, b in zip(slow, fast) for one, other in ((a, b), (b, a)) for box in one
               if box[4] >= THRESHOLD + MARGIN and not any(overlap(box, candidate) >= 0.8 for candidate in other)]
    plates = sum(box[4] >= THRESHOLD for boxes in slow for box in boxes)
    print(f"Detector: {len(pictures)} images, {plates} plates; {len(missing)} found by only one device")

    crops = [c for p, boxes in zip(pictures, slow) for b in boxes if b[4] >= THRESHOLD and (c := crop_plate(p, b[:4])) is not None]
    crops = crops[:: max(1, len(crops) // options.reads)][:options.reads]
    slow_ocr, fast_ocr = vision._build_ocr(False, 2), vision.get_ocr_engine()
    a, b = ([read_text(engine, crop) for crop in crops] for engine in (slow_ocr, fast_ocr))
    print(f"OCR: same text on {sum(x[0] == y[0] for x, y in zip(a, b))} of {len(crops)} plates; "
          f"largest confidence change {max(abs(x[1] - y[1]) for x, y in zip(a, b)):.4f}")
    return 0 if not missing and all(x[0] == y[0] for x, y in zip(a, b)) else 1


if __name__ == "__main__":
    sys.exit(main())
