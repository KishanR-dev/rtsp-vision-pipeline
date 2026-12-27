# rtsp-vision-pipeline

Reproducible multi-stream RTSP + batched YOLOv8n ONNX (CPU) inference pipeline
with measured throughput, backpressure and documented failure modes.

## Layout
  config/streams.yaml      stream list (cam_01..cam_16), ring depth 8, drop-oldest,
                           batch 16 / 15 ms, model + ORT settings, API on :8080
  src/ingest/              per-stream ffmpeg RTSP -> rawvideo pipe -> bounded ring
  src/batch/               cross-stream micro-batcher (max 16 or 15 ms)
  src/infer/               YOLOv8n ONNX Runtime CPU, letterbox, cv2 NMS, annotator
  src/obs/                 prometheus_client metrics (incl. p50/p95/p99-derivable latencies)
  src/api/                 FastAPI :8080 - /metrics, /dashboard (MJPEG), /record
  benchmark/bench.py       ramp harness 4->8->16(->30) -> results/bench_<date>.json
  models/                  YOLOv8n ONNX metadata (source + sha256 in models/README.md)
  scripts/                 model export (export_model.py), RTSP farm & clip helpers
  tests/                   unit and FastAPI smoke tests (pytest)
  outputs/                 recorded annotated mp4s (gitignored); results/ bench JSON

## Setup
  python -m venv .venv
  # Linux/macOS: source .venv/bin/activate | Windows: .venv\Scripts\activate
  pip install -r requirements.txt
  python scripts/export_model.py   # exports models/yolov8n.onnx (gitignored)

## Run (RTSP source farm must be up: bash scripts/rtsp_farm.sh --up, see docs/farm.md)
  python -m src.main --config config/streams.yaml [--streams cam_01,cam_02] [--port 8080]
  then:
    curl -s http://127.0.0.1:8080/metrics | head      # Prometheus metrics
    open http://127.0.0.1:8080/dashboard              # annotated frames + per-stream table
    curl -s -X POST http://127.0.0.1:8080/record -H 'content-type: application/json' \
         -d '{"stream": "cam_01", "seconds": 60}'     # annotated mp4 -> outputs/
    curl -s http://127.0.0.1:8080/record/<job_id>     # job status

## Test & Bench
  pytest
  python benchmark/bench.py --ramp 4,8,16,30
  (30 is skipped with reason: farm provides 16 streams)

## Notes
- CPU-only ONNX Runtime (no GPU on this host): gpu_util is a constant-0 gauge by design.
- Backpressure: per-stream bounded ring (depth 8, strict drop-oldest, per-stream counter);
  batcher pending queue overflow drops with a global counter.
