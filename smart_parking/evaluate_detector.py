"""Measure the plate detector on the dataset's test split."""

import argparse
import tempfile

from ultralytics import YOLO

import vision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image-size", type=int, default=640, help="the app uses 640")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:       # keep earlier results in runs/ untouched
        metrics = YOLO(str(vision.DETECTOR_BUNDLE)).val(
            data="data/plate_detector/data.yaml", split="test", imgsz=options.image_size, batch=4,
            device=vision.resolve_device(), plots=False, project=folder, name="test",
        )
    box = metrics.box
    print(f"Test split at {options.image_size} px: precision {box.mp:.3f}, recall {box.mr:.3f}, "
          f"mAP50 {box.map50:.3f}, mAP50-95 {box.map:.3f}")


if __name__ == "__main__":
    main()
