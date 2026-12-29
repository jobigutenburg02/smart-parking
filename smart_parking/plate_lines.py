"""Turn a plate crop into straight, single lines of text for the OCR model.

The model reads one level line. A tilted plate loses characters, and a two-line
plate cannot be read at all. So the crop is leveled first, and then each row of
text is cut out. Values were chosen on validation photos, not on the test photos.
"""

import cv2
import numpy as np

SIDE_MARGIN, TOP_MARGIN = 0.04, 0.10    # shares of the plate kept around the box
MAX_SLOPE = 0.6                         # about 31 degrees
SMALLEST_SLOPE = 0.03                   # below this, leveling changes nothing useful
ROW_LEVEL = 0.45                        # share of the busiest row that still counts as text
EQUAL_ROWS = 0.65                       # two lines of one plate have similar heights


def crop_plate(image, box):
    """Cut a plate out of the full-resolution frame with a small margin."""
    height, width = image.shape[:2]
    x1, y1, x2, y2 = box
    dx, dy = (x2 - x1) * SIDE_MARGIN + 3, (y2 - y1) * TOP_MARGIN + 3
    crop = image[int(max(0, y1 - dy)):int(min(height, y2 + dy)), int(max(0, x1 - dx)):int(min(width, x2 + dx))]
    return crop.copy() if crop.size else None


def text_slope(gray):
    """Find the slope at which the text's upright strokes line up in the sharpest rows."""
    scale = 64 / gray.shape[0]
    small = cv2.resize(gray, None, fx=scale, fy=scale,
                       interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    edges = np.abs(cv2.Sobel(small, cv2.CV_32F, 1, 0, ksize=3))
    margin = int(edges.shape[1] * 0.06)
    edges[:, :margin] = 0
    edges[:, edges.shape[1] - margin:] = 0
    edges[edges < np.percentile(edges, 75)] = 0
    ys, xs = np.nonzero(edges)
    if len(ys) == 0:
        return 0.0
    weights, xs = edges[ys, xs], xs - edges.shape[1] / 2
    best, sharpest = 0.0, -1.0
    for slope in np.arange(-MAX_SLOPE, MAX_SLOPE + 0.001, 0.02):
        rows = np.bincount((ys - slope * xs + 80).astype(int).clip(0, 239), weights, 240)
        rows = np.convolve(rows, (0.25, 0.5, 0.25), "same")
        sharpness = float(np.square(np.diff(rows)).sum())
        if sharpness > sharpest:
            best, sharpest = float(slope), sharpness
    return best


def level(crop):
    slope = text_slope(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY))
    if abs(slope) < SMALLEST_SLOPE:
        return crop
    height, width = crop.shape[:2]
    shear = np.float32([[1, 0, 0], [-slope, 1, slope * width / 2]])
    return cv2.warpAffine(crop, shear, (width, height), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def text_rows(crop):
    """Return one or two rows of text in a level crop, as (top, bottom)."""
    gray = cv2.GaussianBlur(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (3, 3), 0)
    height, width = gray.shape
    margin = int(width * 0.07)
    edges = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))[:, margin:width - margin]
    strokes = (edges > max(np.percentile(edges, 80), 1)).mean(axis=1)
    window = max(3, int(height * 0.05)) | 1
    strokes = np.convolve(np.pad(strokes, window // 2, "edge"), np.ones(window) / window, "valid")
    changes = np.flatnonzero(np.diff(np.concatenate(([0], (strokes > strokes.max() * ROW_LEVEL).astype(int), [0]))))
    rows = []
    for top, bottom in zip(changes[::2], changes[1::2]):
        if rows and top - rows[-1][1] < height * 0.03:
            rows[-1][1] = bottom
        else:
            rows.append([top, bottom])
    rows = sorted((row for row in rows if row[1] - row[0] >= height * 0.12), key=lambda row: row[0] - row[1])[:2]
    if len(rows) == 2 and rows[1][1] - rows[1][0] < EQUAL_ROWS * (rows[0][1] - rows[0][0]):
        rows = rows[:1]         # the smaller row is a frame, slogan or state name
    return [(int(top), int(bottom)) for top, bottom in sorted(rows)]


def plate_lines(crop):
    """Return the plate's text lines as level images, top to bottom."""
    if min(crop.shape[:2]) < 8:
        return [crop]
    straight = level(crop)
    lines = []
    for top, bottom in text_rows(straight):
        extra = (bottom - top) * 0.14 + 1
        lines.append(straight[int(max(0, top - extra)):int(min(len(straight), bottom + extra))])
    return lines or [straight]
