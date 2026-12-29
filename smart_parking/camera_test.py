import av
import cv2
import queue
import streamlit as st
import threading
from streamlit_webrtc import webrtc_streamer
from vision import detect_plates, recognize_plate_crop

st.set_page_config(page_title="Live Plate Detection")
st.title("Smart Parking — Live Plate Detection")
st.info("YOLO and OCR process sampled frames in the background.")


@st.cache_resource
def get_live_worker():
    frame_jobs = queue.Queue(maxsize=1)
    state = {
        "frame_count": 0,
        "boxes": [],
        "text": "",
        "confidence": 0.0,
        "error": None,
    }
    lock = threading.Lock()

    def worker():
        while True:
            image = frame_jobs.get()

            try:
                detections = detect_plates(image, imgsz=640, conf=0.05)

                boxes = []
                best_crop = None
                best_box_confidence = -1.0
                image_height, image_width = image.shape[:2]

                if detections and detections[0].boxes is not None:
                    for box in detections[0].boxes:
                        x1, y1, x2, y2 = (
                            int(value) for value in box.xyxy[0].cpu().tolist()
                        )
                        box_confidence = float(box.conf[0].item())
                        boxes.append((x1, y1, x2, y2, box_confidence))

                        if box_confidence > best_box_confidence:
                            pad_x = max(2, int((x2 - x1) * 0.05))
                            pad_y = max(2, int((y2 - y1) * 0.12))

                            left = max(0, x1 - pad_x)
                            top = max(0, y1 - pad_y)
                            right = min(image_width, x2 + pad_x)
                            bottom = min(image_height, y2 + pad_y)

                            best_crop = image[top:bottom, left:right].copy()
                            best_box_confidence = box_confidence

                candidates = (
                    recognize_plate_crop(best_crop)
                    if best_crop is not None
                    else []
                )

                with lock:
                    state["boxes"] = boxes
                    state["error"] = None

                    if candidates:
                        best = max(
                            candidates,
                            key=lambda item: item["confidence"],
                        )
                        state["text"] = best["text"]
                        state["confidence"] = best["confidence"]
                    else:
                        state["text"] = ""
                        state["confidence"] = 0.0

            except Exception as error:
                with lock:
                    state["error"] = str(error)

            finally:
                frame_jobs.task_done()

    threading.Thread(target=worker, daemon=True).start()
    return frame_jobs, state, lock


frame_jobs, live_state, state_lock = get_live_worker()


def video_frame_callback(frame):
    image = frame.to_ndarray(format="bgr24")

    with state_lock:
        live_state["frame_count"] += 1
        should_queue_frame = live_state["frame_count"] % 15 == 0

    if should_queue_frame:
        try:
            frame_jobs.put_nowait(image.copy())
        except queue.Full:
            pass

    with state_lock:
        boxes = list(live_state["boxes"])
        plate_text = live_state["text"]
        plate_confidence = live_state["confidence"]
        error = live_state["error"]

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
        status = "OCR error — check terminal"
    elif plate_text:
        status = f"READ: {plate_text} ({plate_confidence:.0%})"
    else:
        status = "Waiting for a readable plate..."

    cv2.putText(
        image,
        status,
        (12, 30),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.7,
        (0, 255, 0),
        2,
    )

    return av.VideoFrame.from_ndarray(image, format="bgr24")


webrtc_streamer(
    key="parking-live-camera",
    video_frame_callback=video_frame_callback,
    media_stream_constraints={
        "video": {
            "width": {"ideal": 640},
            "height": {"ideal": 480},
            "frameRate": {"ideal": 15, "max": 15},
        },
        "audio": False,
    },
)
