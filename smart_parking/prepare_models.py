"""Bundle the detector and OCR model for offline deployment."""

import os
from pathlib import Path
import shutil
import tempfile

from vision import (
    DETECTOR_BUNDLE, LEGACY_DETECTOR, OCR_BUNDLE_DIR, OCR_MODEL_NAME,
)


def complete_model(directory):
    return (directory.is_dir()
            and (directory / "inference.pdiparams").is_file()
            and ((directory / "inference.json").is_file()
                 or (directory / "inference.pdmodel").is_file())
            and ((directory / "inference.yml").is_file()
                 or (directory / "inference.yaml").is_file()))


def main():
    if not DETECTOR_BUNDLE.is_file():
        if not LEGACY_DETECTOR.is_file():
            raise FileNotFoundError(f"Detector weights not found: {LEGACY_DETECTOR}")
        DETECTOR_BUNDLE.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(LEGACY_DETECTOR, DETECTOR_BUNDLE)
    print(f"Detector ready: {DETECTOR_BUNDLE}")

    if complete_model(OCR_BUNDLE_DIR):
        print(f"OCR model already bundled: {OCR_BUNDLE_DIR}")
        return
    if OCR_BUNDLE_DIR.exists():
        raise RuntimeError(f"Incomplete model directory. Inspect it before replacing: {OCR_BUNDLE_DIR}")

    cache = Path(os.environ.get("PADDLE_PDX_CACHE_HOME", str(Path.home() / ".paddlex")))
    source = cache / "official_models" / OCR_MODEL_NAME
    if not complete_model(source):
        print("Downloading the mobile OCR model once. An internet connection is required.")
        from paddleocr import TextRecognition

        engine = TextRecognition(model_name=OCR_MODEL_NAME, device="cpu", enable_mkldnn=False)
        engine.close()
    if not complete_model(source):
        raise FileNotFoundError(f"Downloaded model files were not found at {source}")

    OCR_BUNDLE_DIR.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OCR_BUNDLE_DIR.parent) as staging:
        copy = Path(staging) / OCR_MODEL_NAME
        shutil.copytree(source, copy)
        copy.rename(OCR_BUNDLE_DIR)
    print(f"OCR model bundled: {OCR_BUNDLE_DIR}")


if __name__ == "__main__":
    main()
