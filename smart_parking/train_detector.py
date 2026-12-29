from ultralytics import YOLO


def main():
    model = YOLO("yolov8n.pt")

    model.train(
        data="data/plate_detector/data.yaml",
        epochs=10,
        imgsz=416,
        batch=4,
        fraction=[0.1, 0.1, 0],
        workers=2,
        device="cpu",
        project="runs/plate_detector",
        name="smoke_test",
    )


if __name__ == "__main__":
    main()