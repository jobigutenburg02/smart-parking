# Running the parking demo with local models

The project includes the trained YOLO detector and the English PP-OCRv5 mobile
recognizer. The recognizer reads the plate crop produced by YOLO, so the app
does not need a second OCR text detector. Crops are leveled and split into
lines first, so plates with one or two lines of Latin letters and digits can be
read. Check recognition on your own clips before using it for real parking
decisions.

## Run in WSL

From the `smart_parking` directory, stop the old Streamlit process with
Ctrl+C and run

```bash
PARKING_REQUIRE_LOCAL_MODELS=1 ../.venv/bin/python -m streamlit run app.py
```

Open the local URL printed by Streamlit, choose a clip, then use **Start
inference** and **Play**. The browser plays the original file and draws the
overlay itself, so nothing is re-encoded unless the browser cannot play the format.

To check or restore the model bundle, run

```bash
../.venv/bin/python prepare_models.py
```

If the bundle is already present, this does not download anything. If the OCR
model is missing, the script downloads it once through PaddleOCR and copies it
into the project. Internet access is needed for that download.

## Deploy

Include `models/` with the application files. The expected files are

```text
models/plate_detector.pt
models/ocr/en_PP-OCRv5_mobile_rec/inference.json
models/ocr/en_PP-OCRv5_mobile_rec/inference.pdiparams
models/ocr/en_PP-OCRv5_mobile_rec/inference.yml
```

A server without a desktop also needs `sudo apt install libgl1 libglib2.0-0`.
Install the pinned dependencies in a Linux Python 3.10 environment. The override
file keeps a single OpenCV build

```bash
uv pip install -r requirements.txt --override overrides.txt
```

`requirements.lock.txt` lists the exact versions that were tested, including
indirect packages. `requirements.txt` pins only the direct packages, so
indirect ones may be newer. For an identical environment use
`uv pip install --no-deps -r requirements.lock.txt`.
CPU-only PyTorch wheels may require the PyTorch CPU package index. Do not copy
the WSL virtual environment to the server. The server needs a writable,
persistent `data/` directory for SQLite. Keep real parking records separate
from the deployment artifact.

When a new version needs a newer database, the app upgrades it at the first start
and writes a checked copy to `data/backups/` before that. The app needs write
access to that folder. Backups are never removed automatically.

If a billing history entry could not be saved, it waits in `parking-outbox.db`
next to the database. Do not delete that file, and copy it together with the
database if you move the records. The app empties it by itself.

Run the server with local models required

```bash
PARKING_REQUIRE_LOCAL_MODELS=1 ../.venv/bin/python -m streamlit run app.py
```

Adjust the Python path to the server environment. Both models load in the
background shortly after the first page opens. Each server process keeps its own
copy in memory, about 2 GB in total with a GPU. Settings:

| Variable | Default | Effect |
|---|---|---|
| `PARKING_PRELOAD_MODELS` | `1` | `0` loads the models only when inference first starts |
| `PARKING_REQUIRE_LOCAL_MODELS` | off | `1` refuses to download a missing OCR model |
| `PARKING_OCR_MODEL_DIR` | `models/ocr/en_PP-OCRv5_mobile_rec` | Folder of another copy of the OCR model |
| `PARKING_OCR_CPU_THREADS` | `1` | One thread was as fast as several in tests |
| `PARKING_DB_PATH` | `data/parking.db` | Use another database, for example for demos |
| `PARKING_TIMEZONE` | `Asia/Kolkata` | Time zone for display only. Records are always UTC |
| `PARKING_SAMPLES_DIR` | `samples/` | Folder listed under **Sample clip** |
| `PARKING_CACHE_DIR` | `data/cache/` | Uploads and converted videos, limited to 2 GB |

The detector uses an NVIDIA GPU when PyTorch can, and the CPU otherwise.

The OCR files come from the official
[PaddleOCR mobile model](https://huggingface.co/PaddlePaddle/en_PP-OCRv5_mobile_rec).
The detector is the project's trained `smoke_test-2` checkpoint.
