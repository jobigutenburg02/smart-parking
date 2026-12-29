# Third-party components

The project itself is licensed under [AGPL-3.0](LICENSE). The parts below come from others.

## Included in this repository

| Component | Files | License | Source |
|---|---|---|---|
| Plate detector weights, YOLOv8n fine-tuned with Ultralytics | `smart_parking/models/plate_detector.pt` | [AGPL-3.0](LICENSE), as stated in the file and by [Ultralytics](https://www.ultralytics.com/license) | [ultralytics/ultralytics](https://github.com/ultralytics/ultralytics) |
| Text model `en_PP-OCRv5_mobile_rec`, unmodified | `smart_parking/models/ocr/` | [Apache-2.0](smart_parking/models/ocr/LICENSE) | [PaddlePaddle on Hugging Face](https://huggingface.co/PaddlePaddle/en_PP-OCRv5_mobile_rec) |
| Photos in the screenshots, and the plate texts in `plate_truth.json` | `docs/images/`, `smart_parking/tools/plate_truth.json` | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | "License Plate Recognition" v6 by Roboflow Universe Projects, [Roboflow Universe](https://universe.roboflow.com/roboflow-universe-projects/license-plate-recognition-rxg4e/dataset/6) |

Changes to the photos: they were cropped, scaled, moved across the frame to make a video, and shown with overlays. The detector was trained on 10% of the dataset's training photos. The dataset itself is not included.

The real car in the demo (`docs/images/demo.webp`, `docs/media/demo.mp4`) is not from the dataset. That footage was supplied by the project author and is not covered by the project's license.

## Installed separately

| Package | License |
|---|---|
| ultralytics-opencv-headless | AGPL-3.0 or later |
| paddlepaddle, paddleocr, streamlit, opencv-contrib-python | Apache-2.0 |
| torch | BSD-3-Clause, with parts under Apache-2.0, BSD-2-Clause, BSL-1.0 and MIT |
| torchvision, numpy, psutil, av, nvidia-ml-py | BSD |
| streamlit-webrtc, pytest | MIT |
| CUDA libraries (`nvidia-*`), installed with torch | Mostly NVIDIA's proprietary license |

Licenses were read from the installed packages. The packages for `av` and `opencv-contrib-python` also contain FFmpeg and other libraries under their own terms.

This list is not legal advice.
