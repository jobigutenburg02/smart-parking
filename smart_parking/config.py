"""Settings shared by the app: paths, parking tariff and inference defaults."""

from dataclasses import dataclass
import os
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("PARKING_DB_PATH", PROJECT_DIR / "data" / "parking.db"))
SAMPLES_DIR = Path(os.environ.get("PARKING_SAMPLES_DIR", PROJECT_DIR / "samples"))
CACHE_DIR = Path(os.environ.get("PARKING_CACHE_DIR", PROJECT_DIR / "data" / "cache"))
CACHE_LIMIT_BYTES = 2 * 1024**3
# Records are stored in UTC and shown in this zone, wherever the server runs.
DISPLAY_TIMEZONE = os.environ.get("PARKING_TIMEZONE", "Asia/Kolkata")
VIDEO_TYPES = ("mp4", "m4v", "mov", "webm", "mkv", "avi")


@dataclass(frozen=True)
class Tariff:
    """Parking price. Amounts are in minor units (100 = Rs 1).

    The stay is rounded up to whole minutes. The free minutes are taken off, and
    every started interval after them costs one rate.
    """

    free_minutes: int = 10
    interval_minutes: int = 60
    rate_cents: int = 500


@dataclass(frozen=True)
class InferenceSettings:
    """Options that trade accuracy, speed and resource use."""

    sample_fps: float = 6.0             # frames per video second sent to the models
    detector_confidence: float = 0.20   # YOLO box threshold
    ocr_confidence: float = 0.70        # weaker reads are not counted as votes
    min_votes: int = 3                  # agreeing reads needed to lock a plate
    min_vote_share: float = 0.60
    image_size: int = 640               # YOLO input; 416 changed detections in tests
    queue_size: int = 4                 # decoded frames waiting for inference
    lookahead_seconds: float = 3.0      # how far live inference runs ahead of playback
    read_outside_zone: bool = False     # OCR plates that are not in the zone
    device: str = "auto"                # detector: "auto" (GPU if usable) or "cpu"


TARIFF = Tariff()
