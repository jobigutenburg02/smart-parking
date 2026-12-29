"""Leveling and row cutting on drawn plates. No OCR model is needed."""

import cv2
import numpy as np
import pytest

from plate_lines import crop_plate, level, plate_lines, text_rows, text_slope


def plate(*lines, tilt=0.0, dark=False):
    """Draw a plate with a border and a darker car around it."""
    height, width = 60 * len(lines) + 24, max(len(text) for text in lines) * 34 + 30
    image = np.full((height, width, 3), 235, np.uint8)
    for i, text in enumerate(lines):
        cv2.putText(image, text, (14, 58 + 60 * i), cv2.FONT_HERSHEY_SIMPLEX, 1.7, (25, 25, 25), 4, cv2.LINE_AA)
    cv2.rectangle(image, (1, 1), (width - 2, height - 2), (60, 60, 60), 2)
    if dark:
        image = 255 - image
    image = cv2.copyMakeBorder(image, 12, 12, 8, 8, cv2.BORDER_CONSTANT, value=(70, 60, 60))
    if tilt:
        h, w = image.shape[:2]
        extra = int(abs(tilt) * w / 2)
        image = cv2.copyMakeBorder(image, extra, extra, 0, 0, cv2.BORDER_CONSTANT, value=(70, 60, 60))
        image = cv2.warpAffine(image, np.float32([[1, 0, 0], [tilt, 1, -tilt * w / 2]]), (w, h + 2 * extra),
                               borderValue=(70, 60, 60))
    return image


@pytest.mark.parametrize("lines", [("51F22029",), ("59L1", "91651")])
@pytest.mark.parametrize("tilt", [0.0, 0.25, -0.35])
@pytest.mark.parametrize("dark", [False, True])
def test_each_line_of_text_is_found(lines, tilt, dark):
    image = plate(*lines, tilt=tilt, dark=dark)
    assert len(text_rows(level(image))) == len(lines)


@pytest.mark.parametrize("tilt", [-0.4, -0.2, 0.0, 0.3])
def test_slope_is_measured(tilt):
    gray = cv2.cvtColor(plate("51F22029", tilt=tilt), cv2.COLOR_BGR2GRAY)
    assert text_slope(gray) == pytest.approx(tilt, abs=0.05)


def test_small_slogan_is_not_taken_for_a_second_line():
    image = plate("EVSROCK", "x")
    image[80:, :] = 235
    cv2.putText(image, "state slogan here", (30, 110), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (25, 25, 25), 1, cv2.LINE_AA)
    assert len(text_rows(level(image))) == 1


@pytest.mark.parametrize("shape", [(3, 5), (7, 40), (40, 7), (30, 100)])
def test_empty_or_tiny_crops_do_not_fail(shape):
    lines = plate_lines(np.full((*shape, 3), 90, np.uint8))
    assert len(lines) == 1 and lines[0].size


def test_crop_stays_inside_the_picture():
    image = np.zeros((100, 200, 3), np.uint8)
    assert crop_plate(image, (-5, 80, 60, 120)).shape[0] <= 32
    assert crop_plate(image, (250, 10, 300, 30)) is None


def test_a_plate_needs_every_line_and_is_as_sure_as_its_weakest(monkeypatch):
    import vision

    answers = {"both": [("59L1", 0.99), ("91651", 0.75)], "half": [("59L1", 0.99), ("", 0.0)]}
    for name, expected in (("both", [{"text": "59L191651", "confidence": 0.75}]), ("half", [])):
        reads = iter(answers[name])
        monkeypatch.setattr(vision, "get_ocr_engine", lambda: None)
        monkeypatch.setattr(vision, "run_ocr", lambda engine, image: [next(reads)])
        monkeypatch.setattr(vision, "parse_ocr", lambda results: [
            {"text": text, "confidence": score} for text, score in results if text])
        assert vision.recognize_plate_crop(plate("59L1", "91651")) == expected
