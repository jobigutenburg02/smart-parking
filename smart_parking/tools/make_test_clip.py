"""Build a multi-car test clip with known plates from the dataset's test images.

Each car is a still parking-lane photo moved down the frame, so the plate comes
in from the top, crosses the zone and leaves. It checks tracking, voting and
sync with known answers. It is not a substitute for real footage: there is no
motion blur, and the background moves with the car.
"""

import argparse
from fractions import Fraction
import json
from pathlib import Path
import sys

import av
import cv2
import numpy as np

PROJECT = Path(__file__).resolve().parents[1]
IMAGES = PROJECT / "data" / "plate_detector" / "test" / "images"
# Plates were read from the original photos by an AI assistant (dataset license: CC BY 4.0).
CARS = [("CarLongPlate806_jpg", "51G51008"), ("CarLongPlate558_jpg", "51F22029"),
        ("CarLongPlate973_jpg", "51F78904"), ("CarLongPlate83_jpg", "51F24403"),
        ("CarLongPlate660_jpg", "51F59881"), ("CarLongPlate263_jpg", "52Y6490")]


def lane_frame(photo, progress, width, height):
    """Place the photo so the car drives towards the camera and out of view."""
    canvas = np.full((height, width, 3), 38, np.uint8)
    scale = (0.80 + 0.45 * progress) * width / photo.shape[1]
    scaled = cv2.resize(photo, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
    top = round(height * (-0.75 + 1.45 * progress))
    left = (width - scaled.shape[1]) // 2
    x0, x1 = max(0, left), min(width, left + scaled.shape[1])
    y0, y1 = max(0, top), min(height, top + scaled.shape[0])
    if y1 > y0:
        canvas[y0:y1, x0:x1] = scaled[y0 - top:y1 - top, x0 - left:x1 - left]
    return canvas


def build(target, width=1280, height=720, fps=30, cars=6, seconds=4.0, gap=1.2):
    if not IMAGES.is_dir():
        sys.exit(f"Dataset images were not found in {IMAGES}.")
    truth = []
    with av.open(str(target), "w", options={"movflags": "faststart"}) as output:
        stream = output.add_stream("libx264", rate=Fraction(fps).limit_denominator(1001))
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        stream.options = {"crf": "20", "preset": "veryfast"}
        index = 0
        for name, plate in CARS[:cars]:
            photo = cv2.imread(str(next(IMAGES.glob(f"{name}.rf.*.jpg"))))
            photo = photo[:int(photo.shape[0] * 0.94)]      # cut the camera's own caption
            count = round(seconds * fps)
            truth.append({"plate": plate, "from": index / fps, "to": (index + count) / fps})
            for i in range(count + round(gap * fps)):
                image = (lane_frame(photo, i / (count - 1), width, height) if i < count
                         else np.full((height, width, 3), 38, np.uint8))
                for packet in stream.encode(av.VideoFrame.from_ndarray(image, format="bgr24")):
                    output.mux(packet)
                index += 1
        for packet in stream.encode():
            output.mux(packet)
    target.with_suffix(".json").write_text(json.dumps(truth, indent=2) + "\n")
    return truth


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=PROJECT / "samples" / "synthetic_6_cars.mp4")
    parser.add_argument("--size", default="1280x720")
    parser.add_argument("--fps", type=float, default=30)
    parser.add_argument("--cars", type=int, default=len(CARS))
    options = parser.parse_args()
    w, h = (int(v) for v in options.size.split("x"))
    options.output.parent.mkdir(parents=True, exist_ok=True)
    plates = build(options.output, w, h, options.fps, options.cars)
    print(f"Wrote {options.output} with {len(plates)} cars: {', '.join(p['plate'] for p in plates)}")
