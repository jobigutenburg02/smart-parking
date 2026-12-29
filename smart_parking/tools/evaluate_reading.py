"""Check detection plus text reading on real test photos with labelled plates.

The labels are AI-generated and have not been verified by a person.

Each photo is judged from a single picture. In the app a plate must be read the
same way several times, so one wrong read is not enough to record a vehicle.
"""

import json
from pathlib import Path
import sys

import cv2

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT), str(PROJECT / "tools")]

from check_parity import overlap                                # noqa: E402
from config import InferenceSettings                            # noqa: E402
from plate_lines import crop_plate                              # noqa: E402
import vision                                                   # noqa: E402

TEST = PROJECT / "data" / "plate_detector" / "test"


def main():
    settings = InferenceSettings()
    plates = json.loads((PROJECT / "tools" / "plate_truth.json").read_text())["plates"]
    totals, wrong = {1: [], 2: []}, []
    for plate in plates:
        if not plate["plate"]:
            continue
        image = cv2.imread(str(TEST / "images" / plate["image"]))
        height, width = image.shape[:2]
        rows = (TEST / "labels" / (Path(plate["image"]).stem + ".txt")).read_text().splitlines()
        x, y, w, h = map(float, rows[plate["row"]].split()[1:])
        target = ((x - w / 2) * width, (y - h / 2) * height, (x + w / 2) * width, (y + h / 2) * height)
        found = max(vision.find_plates(image, settings.detector_confidence, settings.image_size),
                    key=lambda box: overlap(box, target), default=None)
        if found is None or overlap(found, target) < 0.5:
            totals[plate["lines"]].append((False, "", 0.0, plate["plate"]))
            continue
        reads = vision.recognize_plate_crop(crop_plate(image, found[:4]))
        best = max(reads, key=lambda r: r["confidence"], default={"text": "", "confidence": 0.0})
        totals[plate["lines"]].append((True, best["text"], best["confidence"], plate["plate"]))
    for lines, results in totals.items():
        detected = sum(r[0] for r in results)
        correct = sum(r[1] == r[3] for r in results)
        counted = [r for r in results if r[1] != r[3] and r[2] >= settings.ocr_confidence and len(r[1]) >= 4]
        print(f"{'Single-line' if lines == 1 else 'Two-line'} plates: {len(results)}; detected {detected}; "
              f"read exactly right {correct} ({correct / len(results):.0%}); "
              f"wrong but confident enough to count as a vote {len(counted)}")
        wrong += [r for r in results if r[1] != r[3]]
    print("Misses (read, confidence, truth):", ", ".join(f"{r[1] or '-'} {r[2]:.2f} {r[3]}" for r in wrong if len(r[3])))


if __name__ == "__main__":
    main()
