"""Device choice and the fallback from GPU to CPU, without loading a model."""

import pytest

import vision


class FakeDetector:
    def __init__(self, gpu_works=True):
        self.gpu_works, self.used, self.predictor = gpu_works, [], object()

    def predict(self, source, device, **options):
        self.used.append(device)
        if device != "cpu" and not self.gpu_works:
            raise RuntimeError("CUDA error")
        return ["result"]


@pytest.fixture
def detector(monkeypatch):
    fake = FakeDetector()
    monkeypatch.setattr(vision, "_gpu_failed", False)
    monkeypatch.setattr(vision, "get_plate_detector", lambda: fake)
    monkeypatch.setattr("torch.cuda.is_available", lambda: True)
    return fake


def test_gpu_is_used_when_available_and_cpu_when_chosen(detector):
    assert vision.detect_plates(None) == ["result"] and vision.detect_plates(None, "cpu") == ["result"]
    assert detector.used == ["cuda:0", "cpu"]


def test_failing_gpu_loses_no_frame_and_is_not_tried_again(detector):
    detector.gpu_works = False
    assert vision.detect_plates(None) == ["result"]
    assert vision.detect_plates(None) == ["result"]
    assert detector.used == ["cuda:0", "cpu", "cpu"]
    assert "GPU failed" in vision.describe_devices()["detector"]


def test_no_gpu_means_cpu(detector, monkeypatch):
    monkeypatch.setattr("torch.cuda.is_available", lambda: False)
    vision.detect_plates(None)
    assert detector.used == ["cpu"] and vision.describe_devices()["detector"] == "CPU"


def test_cpu_errors_are_not_hidden(detector, monkeypatch):
    monkeypatch.setattr(detector, "predict", lambda **_: (_ for _ in ()).throw(RuntimeError("broken model")))
    with pytest.raises(RuntimeError, match="broken model"):
        vision.detect_plates(None, "cpu")


def test_unknown_device_is_refused():
    with pytest.raises(ValueError):
        vision.resolve_device("tpu")
