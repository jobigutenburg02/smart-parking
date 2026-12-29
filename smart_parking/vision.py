"""Shared detection and OCR models.

The detector runs on an NVIDIA GPU when PyTorch can use one and falls back to
the CPU otherwise. OCR runs on the CPU with oneDNN.
"""

from concurrent.futures import ThreadPoolExecutor
import ctypes
import gc
import logging
import os
from pathlib import Path
from threading import Lock, RLock

from clock import elapsed
from config import InferenceSettings
from plate_lines import crop_plate, plate_lines

log = logging.getLogger(__name__)

PROJECT_DIR = Path(__file__).resolve().parent
OCR_MODEL_NAME = "en_PP-OCRv5_mobile_rec"
OCR_BUNDLE_DIR = PROJECT_DIR / "models" / "ocr" / OCR_MODEL_NAME
DETECTOR_BUNDLE = PROJECT_DIR / "models" / "plate_detector.pt"
LEGACY_DETECTOR = (PROJECT_DIR / "runs" / "detect" / "runs" / "plate_detector"
                   / "smoke_test-2" / "weights" / "best.pt")

_detector = None
_ocr = None
_ocr_backend = ""
_gpu_failed = False
_warm = set()
_init_lock = RLock()
_detector_lock = Lock()
# All OCR work runs on this one thread. OpenMP keeps its thread limit per calling
# thread, so running OCR anywhere else used every core and took 4 times longer.
_ocr_thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="parking-ocr")


def resolve_device(choice="auto"):
    """Turn a device setting into 'cuda:0' or 'cpu'."""
    if choice not in ("auto", "cpu"):
        raise ValueError("Device must be auto or cpu.")
    if choice == "cpu" or _gpu_failed:
        return "cpu"
    import torch

    return "cuda:0" if torch.cuda.is_available() else "cpu"


def describe_devices(choice="auto"):
    """Name the hardware each model really uses."""
    device = resolve_device(choice)
    if device == "cpu":
        detector = "CPU (GPU failed, see log)" if _gpu_failed and choice == "auto" else "CPU"
    else:
        import torch

        detector = torch.cuda.get_device_name(0)
    return {"detector": detector, "ocr": _ocr_backend or "CPU"}


def get_plate_detector():
    global _detector
    with _init_lock:
        if _detector is None:
            from ultralytics import YOLO

            weights = DETECTOR_BUNDLE if DETECTOR_BUNDLE.is_file() else LEGACY_DETECTOR
            if not weights.is_file():
                raise FileNotFoundError(f"YOLO weights not found: {weights}")
            _detector = YOLO(str(weights))
        return _detector


def _build_ocr(onednn, threads):
    from paddleocr import TextRecognition

    configured = os.environ.get("PARKING_OCR_MODEL_DIR")
    model_dir = Path(configured).expanduser() if configured else OCR_BUNDLE_DIR
    if configured and not model_dir.is_dir():
        raise FileNotFoundError(f"OCR model directory not found: {model_dir}")
    if not model_dir.is_dir() and os.environ.get("PARKING_REQUIRE_LOCAL_MODELS") == "1":
        raise FileNotFoundError(
            f"OCR model missing at {model_dir}. Run python prepare_models.py first."
        )
    options = {"model_name": OCR_MODEL_NAME, "device": "cpu",
               "enable_mkldnn": onednn, "cpu_threads": threads}
    if model_dir.is_dir():
        options["model_dir"] = str(model_dir)
    return TextRecognition(**options)


def _limit_openmp(threads):
    """Limit OpenMP on the calling thread, in every OpenMP library loaded.

    Paddle may use the copy that comes with PyTorch, which ignores cpu_threads.
    """
    try:
        maps = Path("/proc/self/maps").read_text().splitlines()
    except OSError:             # not Linux: keep the library defaults
        return
    names = ("libgomp", "libiomp5", "libomp")
    for library in {line.split()[-1] for line in maps if any(name in line for name in names)}:
        ctypes.CDLL(library).omp_set_num_threads(threads)


def _create_ocr():
    """Build the OCR engine on the OCR thread and check that it runs."""
    import numpy as np

    threads = int(os.environ.get("PARKING_OCR_CPU_THREADS", "1"))
    blank = np.zeros((48, 160, 3), np.uint8)
    try:
        engine, backend = _build_ocr(True, threads), "CPU, oneDNN"
        _limit_openmp(threads)
        list(engine.predict(input=blank, batch_size=1))
    except FileNotFoundError:
        raise
    except Exception:           # some CPUs cannot run every oneDNN kernel
        log.warning("oneDNN is not usable here; OCR will be slower", exc_info=True)
        engine, backend = _build_ocr(False, threads), "CPU"
        _limit_openmp(threads)
        list(engine.predict(input=blank, batch_size=1))
    return engine, f"{backend}, {threads} thread{'s' if threads > 1 else ''}"


def get_ocr_engine():
    """Load OCR once. oneDNN gave the same text about 3.5 times faster, and one
    thread was as fast as several while leaving cores free for decoding."""
    global _ocr, _ocr_backend
    with _init_lock:
        if _ocr is None:
            _ocr, _ocr_backend = _ocr_thread.submit(_create_ocr).result()
        return _ocr


def run_ocr(engine, image):
    """Run an engine on the OCR thread."""
    return _ocr_thread.submit(lambda: list(engine.predict(input=image, batch_size=1))).result()


def detect_plates(image, device="auto", **options):
    """Run the detector. If the GPU fails, continue on the CPU."""
    global _gpu_failed
    options.setdefault("verbose", False)
    detector = get_plate_detector()
    with _detector_lock:
        target = resolve_device(device)
        try:
            return detector.predict(source=image, device=target, **options)
        except RuntimeError:        # includes CUDA out-of-memory errors
            if target == "cpu":
                raise
            log.exception("GPU inference failed; switching the detector to the CPU")
            _gpu_failed = True
            detector.predictor = None
            return detector.predict(source=image, device="cpu", **options)


def load_models(device="auto"):
    """Load both models and run each once, because the first call is slow."""
    import numpy as np

    with _init_lock:
        started = elapsed()
        target = resolve_device(device)
        if target in _warm and _ocr is not None:
            return
        find_plates(np.zeros((720, 1280, 3), np.uint8), 0.5, 640, device)
        _warm.add(target)
        detector_ready = elapsed()
        get_ocr_engine()
        # Streamlit runs a full garbage collection after every page update. With
        # the model libraries loaded that paused inference for about 170 ms each
        # time. They live until exit anyway, so exclude them from collection.
        gc.collect()
        gc.freeze()
        log.info("Models ready in %.1f s (detector %.1f s on %s, OCR %.1f s)", elapsed() - started,
                 detector_ready - started, target, elapsed() - detector_ready)


def find_plates(image, confidence, image_size, device="auto"):
    """Return plate boxes as (x1, y1, x2, y2, confidence) in pixels."""
    boxes = detect_plates(image, device, conf=confidence, imgsz=image_size)[0].boxes
    if boxes is None or len(boxes) == 0:
        return []
    return [tuple(row[:5]) for row in boxes.data.cpu().tolist()]


def recognize_plate_crop(plate_crop):
    """Read a cropped plate with one or two lines of text."""
    if plate_crop is None or plate_crop.size == 0:
        return []
    engine = get_ocr_engine()
    lines = [parse_ocr(run_ocr(engine, line)) for line in plate_lines(plate_crop)]
    if not all(lines):
        return []           # half a plate is not a read
    # A plate is only as certain as its least certain line.
    return [{"text": "".join(line[0]["text"] for line in lines),
             "confidence": min(line[0]["confidence"] for line in lines)}]


def parse_ocr(results):
    """Turn PaddleOCR results into uppercase plate text with its confidence."""
    candidates = []
    for result in results:
        data = result.json
        data = data.get("res", data)
        texts, scores = data.get("rec_text", ""), data.get("rec_score", 0)
        if isinstance(texts, str):
            texts, scores = [texts], [scores]
        for raw_text, score in zip(texts, scores):
            text = "".join(c for c in str(raw_text).upper() if c.isascii() and c.isalnum())
            if text:
                candidates.append({"text": text, "confidence": float(score)})
    return candidates


def recognize_plate_text(image_bytes):
    """Find and read the plates in a photo, with the same settings as video."""
    import cv2
    import numpy as np

    image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Could not read that image.")
    settings = InferenceSettings()
    candidates = []
    for box in find_plates(image, settings.detector_confidence, settings.image_size):
        crop = crop_plate(image, box[:4])
        if crop is not None:
            candidates.extend(recognize_plate_crop(crop))
    return candidates


def summarize_votes(frame_candidates):
    from collections import defaultdict

    votes = defaultdict(list)
    for candidates in frame_candidates:
        if candidates:
            best = max(candidates, key=lambda item: item["confidence"])
            votes[best["text"]].append(best["confidence"])
    if not votes:
        return None
    text, scores = max(votes.items(), key=lambda item: (
        len(item[1]), sum(item[1]) / len(item[1])
    ))
    return {"text": text, "confidence": sum(scores) / len(scores),
            "votes": len(scores), "frames_total": len(frame_candidates)}


def recognize_plate_frames(frame_images):
    return summarize_votes([recognize_plate_text(image) for image in frame_images])
