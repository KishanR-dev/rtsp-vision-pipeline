#!/usr/bin/env python
"""Export YOLOv8n to ONNX (raw head) and record provenance in models/README.md."""
import hashlib
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    from ultralytics import YOLO, settings
    print("ultralytics", YOLO.__version__ if hasattr(YOLO, "__version__") else "?")
    model = YOLO("yolov8n.pt")                      # official Ultralytics weights (auto-download)
    out = model.export(format="onnx", imgsz=640, half=False)  # raw head (end2end=False)
    print("exported to", out)
    dst = os.path.join(ROOT, "models", "yolov8n.onnx")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    import shutil
    shutil.copyfile(out, dst)
    digest = sha256(dst)
    size = os.path.getsize(dst)
    print("sha256", digest, "bytes", size)
    rel_dst = os.path.relpath(dst, ROOT).replace("\\", "/")
    info = {"path": rel_dst, "sha256": digest, "size_bytes": size,
            "source": "ultralytics YOLOv8n.pt official weights, exported via ultralytics export(format='onnx', imgsz=640)",
            "license": "AGPL-3.0 (Ultralytics YOLOv8)"}
    with open(os.path.join(ROOT, "models", "model.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, indent=2)
    print("wrote models/model.json")


if __name__ == "__main__":
    main()
