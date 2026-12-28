"""Unit tests for the inference backends (Stage A: G2 -> G3 observability)."""
from unittest import mock

import numpy as np

from src.infer.model import TensorRTBackend


def test_tensorrt_backend_initial_state():
    b = TensorRTBackend("models/yolov8n.onnx")
    assert b._loaded is False
    assert b._net is None
    assert b.device == "cuda:0"


def test_tensorrt_backend_loaded_detection():
    """mock _net -> _load() takes the early-return path and sets _loaded=True,
    then predict() returns the per-frame detections list."""
    backend = TensorRTBackend("models/yolov8n.onnx")
    assert backend._loaded is False
    fake = mock.MagicMock()
    fake.return_value = ([[(10, 10, 50, 50, 0.9, 0)]], 0.0, 1.0)
    backend._net = fake
    dets = backend.predict(np.zeros((720, 1280, 3), dtype=np.uint8))
    assert backend._loaded is True
    assert isinstance(dets, list)
    assert len(dets) == 1


def test_tensorrt_backend_callable_batch():
    """MicroBatcher calls backend(frames) -> (list[dets], t0, t1)."""
    backend = TensorRTBackend("models/yolov8n.onnx")
    fake = mock.MagicMock()
    fake.return_value = ([[(10, 10, 50, 50, 0.9, 0)], []], 0.0, 1.0)
    backend._net = fake
    frames = [np.zeros((720, 1280, 3), dtype=np.uint8)] * 2
    dets_list, t0, t1 = backend(frames)
    assert backend._loaded is True
    assert len(dets_list) == 2
    assert t1 >= t0


def test_yolo_postprocess_cxcywh():
    """Verify YOLOv8 raw head (84, 8400) cxcywh decoding maps back to 720p xyxy."""
    from src.infer.model import YoloOnnx
    yolo = object.__new__(YoloOnnx)
    yolo.input_size = 640
    yolo.conf = 0.25
    yolo.iou = 0.45

    raw = np.zeros((84, 8400), dtype=np.float32)
    # Anchor 0: centered at (320, 320), size (200, 100), class 5 ('bus') score 0.9
    raw[0:4, 0] = [320.0, 320.0, 200.0, 100.0]
    raw[4 + 5, 0] = 0.9
    # 1280x720 -> scale = 0.5, pad_l = 0, pad_t = 140
    dets = yolo._postprocess_one(raw, scale=0.5, pad_l=0, pad_t=140, shape=(720, 1280))
    assert len(dets) == 1
    x1, y1, x2, y2, conf, cls_id = dets[0]
    assert cls_id == 5
    assert conf > 0.89
    assert (x1, y1, x2, y2) == (440, 260, 840, 460)
