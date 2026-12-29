"""The original video analysis, kept unchanged as the benchmark's starting point.

It sampled about 3 frames per second on the CPU, read every detected plate, then
re-encoded the whole video with the overlay before anything could be shown. The
functions below are copied from the first commit. Only the two model helpers at
the top were added, with the original settings.
"""

from contextlib import contextmanager
from fractions import Fraction
from io import BytesIO
import math
from pathlib import Path
import tempfile

from clock import elapsed
import vision

_ocr = None
model_ms = []           # detection plus text reading, one entry per analyzed frame


def load():
    """Load both models with the original options: CPU, 2 OCR threads, no oneDNN."""
    global _ocr
    vision.get_plate_detector()
    _ocr = vision._build_ocr(False, 2)


def detect_plates(image, **options):
    started = elapsed()
    result = vision.detect_plates(image, "cpu", **options)
    model_ms.append((elapsed() - started) * 1000)
    return result


def recognize_plate_crop(crop):
    if crop is None or crop.size == 0:
        return []
    started = elapsed()
    result = vision.parse_ocr(list(_ocr.predict(input=crop, batch_size=1)))
    model_ms[-1] += (elapsed() - started) * 1000
    return result


@contextmanager
def open_video(video_bytes):
    import cv2

    path = None
    capture = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as video:
            video.write(video_bytes)
            path = Path(video.name)
        capture = cv2.VideoCapture(str(path))
        if not capture.isOpened():
            raise ValueError("Could not open the video.")
        yield capture
    finally:
        if capture is not None:
            capture.release()
        if path is not None:
            path.unlink(missing_ok=True)


def preview_frame(frame):
    import cv2

    height, width = frame.shape[:2]
    scale = min(1.0, 1280 / width)
    size = (max(2, int(width * scale) // 2 * 2),
            max(2, int(height * scale) // 2 * 2))
    return cv2.resize(frame, size) if size != (width, height) else frame


def analyze_lane_samples(video_bytes):
    """Sample plate boxes and OCR about three times per second."""
    samples = []
    with open_video(video_bytes) as capture:
        import cv2

        fps = capture.get(cv2.CAP_PROP_FPS) or 25
        stride = max(1, round(fps / 3))
        index = 0
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if index % stride == 0:
                frame = preview_frame(frame)
                height, width = frame.shape[:2]
                predictions = detect_plates(frame, imgsz=640, conf=0.20)
                plates = []
                if predictions and predictions[0].boxes is not None:
                    boxes = sorted(predictions[0].boxes,
                                   key=lambda box: float(box.conf[0].item()),
                                   reverse=True)[:3]
                    for box in boxes:
                        x1, y1, x2, y2 = (int(v) for v in box.xyxy[0].cpu().tolist())
                        x1, x2 = max(0, x1), min(width, x2)
                        y1, y2 = max(0, y1), min(height, y2)
                        if x2 <= x1 or y2 <= y1:
                            continue
                        crop = frame[max(0, y1 - 3):min(height, y2 + 3),
                                     max(0, x1 - 3):min(width, x2 + 3)]
                        candidates = recognize_plate_crop(crop)
                        best = max(candidates, key=lambda item: item["confidence"], default=None)
                        readable = best and best["confidence"] >= 0.70
                        ok_crop, encoded = cv2.imencode(".jpg", crop)
                        import base64
                        thumbnail = base64.b64encode(encoded).decode("ascii") if ok_crop else ""
                        plates.append((x1, y1, x2, y2,
                                       best["text"] if readable else "",
                                       best["confidence"] if readable else 0.0, thumbnail))
                samples.append((index, plates))
            index += 1
    if not samples:
        raise ValueError("The video contains no readable frames.")
    return samples


def plate_state_samples(samples, zone, width, height, fps):
    """Classify sampled boxes using their centers and consecutive OCR reads."""
    import cv2
    import numpy as np

    polygon = np.array([(x * (width - 1), y * (height - 1)) for x, y in zone],
                       dtype=np.float32)
    previous = set()
    states = []
    for index, plates in samples:
        current = set()
        boxes = []
        for plate in plates:
            x1, y1, x2, y2, text = plate[:5]
            center = ((x1 + x2) / 2, (y1 + y2) / 2)
            inside = cv2.pointPolygonTest(polygon, center, False) >= 0
            if inside and text:
                current.add(text)
            status = "IDLE" if not inside else "LOCKED" if text and text in previous else "READING"
            boxes.append({"box": (x1, y1, x2, y2), "status": status,
                          "text": text if status == "LOCKED" else "",
                          "image": plate[6] if len(plate) > 6 else ""})
        previous = current
        primary = next((b for b in boxes if b["status"] == "LOCKED"), None)
        primary = primary or next((b for b in boxes if b["status"] == "READING"), None)
        image = primary["image"] if primary else ""
        for box in boxes:
            box.pop("image")
        states.append({"time": index / fps, "boxes": boxes,
                       "status": primary["status"] if primary else "IDLE",
                       "text": primary["text"] if primary else "",
                       "image": image})
    return states


def draw_demo_barrier(frame, left, right, y, openness):
    """Draw the simulated gate arm at the passage line."""
    import cv2

    length = max(10, int((right - left) * 0.75))
    angle = math.radians(75 * openness)
    dx, dy = length * math.cos(angle), -length * math.sin(angle)
    cv2.line(frame, (left, y), (left, min(frame.shape[0] - 1, y + 38)), (55, 55, 55), 9)
    for segment in range(16):
        a, b = segment / 16, (segment + 1) / 16
        start = (round(left + dx * a), round(y + dy * a))
        end = (round(left + dx * b), round(y + dy * b))
        cv2.line(frame, start, end, (245, 245, 245) if segment % 2 == 0 else (55, 55, 220), 6)


def render_lane_preview(video_bytes, samples, zone, payment_plate=None, paid=False,
                        line_y=None, passage=None):
    """Render an H.264 preview. Payment is shown only for a matching plate in the zone."""
    import av
    import cv2
    import numpy as np

    output = BytesIO()
    with open_video(video_bytes) as capture:
        fps = capture.get(cv2.CAP_PROP_FPS) or 25
        ok, first = capture.read()
        if not ok:
            raise ValueError("The video contains no readable frames.")
        first = preview_frame(first)
        height, width = first.shape[:2]
        polygon = np.array([(round(x * (width - 1)), round(y * (height - 1)))
                            for x, y in zone], dtype=np.int32)
        states = plate_state_samples(samples, zone, width, height, fps)
        lock_at = next((s["time"] for s in states
                        if s["status"] == "LOCKED" and s["text"] == payment_plate), None)
        with av.open(output, mode="w", format="mp4") as container:
            stream = container.add_stream("libx264", rate=Fraction(str(round(fps, 3))).limit_denominator(1001))
            stream.width, stream.height = width, height
            stream.pix_fmt = "yuv420p"
            stream.options = {"crf": "25", "preset": "fast"}
            index = 0
            sample_index = 0
            frame = first
            while True:
                while sample_index + 1 < len(samples) and samples[sample_index + 1][0] <= index:
                    sample_index += 1
                overlay = frame.copy()
                cv2.fillPoly(overlay, [polygon], (237, 185, 0))
                frame = cv2.addWeighted(overlay, 0.12, frame, 0.88, 0)
                cv2.polylines(frame, [polygon], True, (237, 185, 0), 3)
                zone_label = tuple(polygon[0])
                cv2.putText(frame, "MONITORING ZONE", (zone_label[0], max(20, zone_label[1] - 8)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.55, (237, 185, 0), 2, cv2.LINE_AA)
                if line_y is not None:
                    fraction = (line_y - zone[0][1]) / max(0.001, zone[3][1] - zone[0][1])
                    left = int((zone[0][0] + fraction * (zone[3][0] - zone[0][0])) * (width - 1))
                    right = int((zone[1][0] + fraction * (zone[2][0] - zone[1][0])) * (width - 1))
                    line_pixel = int(line_y * (height - 1))
                    cv2.line(frame, (left, line_pixel), (right, line_pixel), (0, 210, 255), 2)
                    cv2.putText(frame, "PASSAGE LINE", (left, max(20, line_pixel - 8)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 210, 255), 2, cv2.LINE_AA)
                    if paid and lock_at is not None:
                        seconds = index / fps
                        opening_start = lock_at + 0.35
                        openness = max(0, min(1, (seconds - opening_start) / 0.6))
                        draw_demo_barrier(frame, left, right, line_pixel, openness)
                for box in states[sample_index]["boxes"]:
                    x1, y1, x2, y2 = box["box"]
                    status, text = box["status"], box["text"]
                    color = {"IDLE": (205, 205, 205), "READING": (0, 220, 255),
                             "LOCKED": (65, 205, 65)}[status]
                    cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
                    label = text if status == "LOCKED" else "PLATE?" if status == "READING" else "IDLE"
                    cv2.putText(frame, label, (x1, max(20, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX,
                                0.55, color, 2, cv2.LINE_AA)
                video_frame = av.VideoFrame.from_ndarray(frame, format="bgr24")
                for packet in stream.encode(video_frame):
                    container.mux(packet)
                index += 1
                ok, next_frame = capture.read()
                if not ok:
                    break
                frame = preview_frame(next_frame)
            for packet in stream.encode():
                container.mux(packet)
    return output.getvalue()
