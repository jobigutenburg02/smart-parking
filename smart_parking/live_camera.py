import av
import cv2
import queue
import streamlit as st
import threading
from collections import Counter, deque
from streamlit_webrtc import webrtc_streamer
from vision import detect_plates, recognize_plate_crop


@st.cache_resource
def get_live_worker():
    frame_jobs = queue.Queue(maxsize=1)
    stable_events = queue.Queue(maxsize=10)

    state = {
        "frame_count": 0,
        "boxes": [],
        "text": "",
        "confidence": 0.0,
        "vote_count": 0,
        "vote_total": 0,
        "error": None,
    }

    lock = threading.Lock()

    def worker():
        history = deque(maxlen=5)
        latched_plate = None
        missed_reads = 0

        while True:
            image = frame_jobs.get()

            try:
                detections = detect_plates(image, imgsz=640, conf=0.05)

                boxes = []
                best_crop = None
                best_detection_confidence = -1.0
                height, width = image.shape[:2]

                if detections and detections[0].boxes is not None:
                    for box in detections[0].boxes:
                        x1, y1, x2, y2 = (
                            int(value) for value in box.xyxy[0].cpu().tolist()
                        )
                        detection_confidence = float(box.conf[0].item())

                        boxes.append(
                            (x1, y1, x2, y2, detection_confidence)
                        )

                        if detection_confidence > best_detection_confidence:
                            pad_x = max(2, int((x2 - x1) * 0.05))
                            pad_y = max(2, int((y2 - y1) * 0.12))

                            left = max(0, x1 - pad_x)
                            top = max(0, y1 - pad_y)
                            right = min(width, x2 + pad_x)
                            bottom = min(height, y2 + pad_y)

                            best_crop = image[top:bottom, left:right].copy()
                            best_detection_confidence = detection_confidence

                candidates = (
                    recognize_plate_crop(best_crop)
                    if best_crop is not None
                    else []
                )

                plate_text = ""
                plate_confidence = 0.0

                if candidates:
                    best = max(candidates, key=lambda item: item["confidence"])
                    plate_text = best["text"]
                    plate_confidence = float(best["confidence"])

                vote_count = 0
                vote_total = 0

                if plate_text and plate_confidence >= 0.70:
                    history.append((plate_text, plate_confidence))
                    missed_reads = 0

                    counts = Counter(text for text, _ in history)
                    winner, vote_count = counts.most_common(1)[0]
                    vote_total = len(history)

                    winning_confidences = [
                        confidence
                        for text, confidence in history
                        if text == winner
                    ]
                    average_confidence = (
                        sum(winning_confidences) / len(winning_confidences)
                    )

                    stable = (
                        vote_count >= 3
                        and vote_count / vote_total >= 0.60
                        and average_confidence >= 0.70
                    )

                    if stable and winner != latched_plate:
                        event = {
                            "text": winner,
                            "confidence": average_confidence,
                            "votes": vote_count,
                            "frames_total": vote_total,
                        }

                        try:
                            stable_events.put_nowait(event)
                            latched_plate = winner
                        except queue.Full:
                            pass
                else:
                    history.append(None)
                    missed_reads += 1

                    if missed_reads >= 3:
                        history.clear()
                        latched_plate = None

                with lock:
                    state["boxes"] = boxes
                    state["text"] = plate_text
                    state["confidence"] = plate_confidence
                    state["vote_count"] = vote_count
                    state["vote_total"] = vote_total
                    state["error"] = None

            except Exception as error:
                history.append(None)
                missed_reads += 1

                if missed_reads >= 3:
                    history.clear()
                    latched_plate = None

                with lock:
                    state["error"] = str(error)

            finally:
                frame_jobs.task_done()

    threading.Thread(target=worker, daemon=True).start()

    return frame_jobs, state, lock, stable_events


def consume_stable_camera_event():
    _, _, _, stable_events = get_live_worker()

    try:
        return stable_events.get_nowait()
    except queue.Empty:
        return None


def make_video_callback(frame_jobs, state, lock):
    def video_frame_callback(frame):
        image = frame.to_ndarray(format="bgr24")

        with lock:
            state["frame_count"] += 1
            queue_frame = state["frame_count"] % 15 == 0

        if queue_frame:
            try:
                frame_jobs.put_nowait(image.copy())
            except queue.Full:
                pass

        with lock:
            boxes = list(state["boxes"])
            plate_text = state["text"]
            plate_confidence = state["confidence"]
            vote_count = state["vote_count"]
            vote_total = state["vote_total"]
            error = state["error"]

        for x1, y1, x2, y2, confidence in boxes:
            cv2.rectangle(image, (x1, y1), (x2, y2), (0, 185, 237), 2)
            cv2.putText(
                image,
                f"PLATE {confidence:.0%}",
                (x1, max(20, y1 - 8)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (0, 185, 237),
                2,
            )

        if error:
            label = "OCR error — check terminal"
        elif plate_text:
            label = f"READ: {plate_text} ({plate_confidence:.0%})"
        else:
            label = "Waiting for a readable plate..."

        cv2.putText(
            image,
            label,
            (12, 30),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (0, 255, 0),
            2,
        )

        if vote_total:
            cv2.putText(
                image,
                f"VOTE: {vote_count}/{vote_total}",
                (12, 60),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (0, 255, 255),
                2,
            )

        return av.VideoFrame.from_ndarray(image, format="bgr24")

    return video_frame_callback


def show_live_camera():
    frame_jobs, state, lock, _ = get_live_worker()

    st.markdown("### EXIT LANE 01 · LIVE ANPR")

    webrtc_streamer(
        key="smart-parking-live-camera",
        video_frame_callback=make_video_callback(frame_jobs, state, lock),
        media_stream_constraints={
            "video": {
                "width": {"ideal": 640},
                "height": {"ideal": 480},
                "frameRate": {"ideal": 15, "max": 15},
            },
            "audio": False,
        },
    )
