import os
from pathlib import Path
import sys
import tempfile

import pytest

# Set before any project import: every default path now points to a temp folder,
# so tests can never write to real parking records.
_TEMP = Path(tempfile.mkdtemp(prefix="parking-tests-"))
os.environ["PARKING_DB_PATH"] = str(_TEMP / "app.db")
os.environ["PARKING_SAMPLES_DIR"] = str(_TEMP / "samples")
os.environ["PARKING_CACHE_DIR"] = str(_TEMP / "cache")
os.environ["PARKING_PRELOAD_MODELS"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture
def db(tmp_path):
    """A throwaway database, so tests never touch real parking records."""
    from database import initialize_database

    return initialize_database(tmp_path / "parking.db")


@pytest.fixture
def backdate(db):
    """Move a session's entry into the past so a fee applies."""
    import sqlite3
    from datetime import datetime, timedelta, timezone

    def apply(token, hours):
        entry = datetime.now(timezone.utc) - timedelta(hours=hours)
        with sqlite3.connect(db) as connection:
            connection.execute("UPDATE parking_sessions SET entry_time_utc = ? WHERE ticket_token = ?",
                               (entry.isoformat(timespec="seconds"), token))
    return apply


def crossing(plate, line_y=0.75):
    points = [{"seconds": 1 + i * 0.2, "x": 0.5, "y": y, "plate_text": plate}
              for i, y in enumerate((0.60, 0.67, 0.72, 0.78, 0.83, 0.88))]
    return {"plate_text": plate, "line_y": line_y, "direction": "Toward bottom",
            "opened_at": points[0]["seconds"], "passed_at": points[-1]["seconds"],
            "observations": points}
