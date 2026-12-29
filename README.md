# rtsp-vision-pipeline

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/KishanR-dev/rtsp-vision-pipeline/blob/main/notebooks/colab_demo.ipynb)

Reproducible multi-stream RTSP + batched YOLOv8n ONNX (CPU) inference pipeline
with measured throughput, bounded backpressure, and documented failure modes.

https://github.com/user-attachments/assets/bee1a2a1-b164-498c-b100-d0366b3971d5




## Layout
  config/streams.yaml         stream list (cam_01..cam_16), ring depth 8, drop-oldest,
                              batch 16 / 15 ms, model + ORT settings, API on :8080
  config/mediamtx.rtsp-farm.yml  local MediaMTX RTSP server config (:8554)
  src/ingest/                 per-stream ffmpeg RTSP -> rawvideo pipe -> bounded ring
  src/batch/                  cross-stream micro-batcher (max 16 or 15 ms, per-stream fair cap)
  src/infer/                  YOLOv8n ONNX Runtime CPU, letterbox, cv2 NMS, annotator
  src/obs/                    prometheus_client metrics (p50/p95/p99-derivable histograms, backpressure)
  src/api/                    FastAPI :8080 - /metrics, /dashboard (MJPEG), /api/streams, /record
  benchmark/bench.py          ramp harness 4->8->16(->30) -> results/bench_<date>.json
  models/                     YOLOv8n ONNX metadata (source + sha256 in models/README.md)
  scripts/                    model export, RTSP farm, synthetic clip generator, Docker entrypoint
  tests/                      unit and FastAPI smoke tests (pytest)
  results/                    benchmark JSON & summary (see results/README.md)
  outputs/                    recorded annotated mp4s (gitignored)

## Prerequisites & Platform Support
- **Core pipeline, FastAPI server, and `pytest`**: Python 3.10+ on Linux, macOS, or Windows (`ffmpeg` on `PATH` required for live RTSP ingest).
- **Local RTSP source farm (`scripts/rtsp_farm.sh`, `scripts/gen_clips.sh`)**: requires **Linux / WSL2 / Docker** (`bash`, Linux `bin/mediamtx`, and `/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf`).
  - Use the provided `Dockerfile` to run the full self-contained RTSP farm + pipeline anywhere (including Hugging Face Spaces or Render).

## Setup
```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate | Windows: .venv\Scripts\activate
pip install -r requirements.txt
python scripts/export_model.py   # exports models/yolov8n.onnx (gitignored)
```

## Run (RTSP source farm must be up: `bash scripts/rtsp_farm.sh --up`, see `docs/farm.md`)
```bash
python -m src.main --config config/streams.yaml [--streams cam_01,cam_02] [--port 8080]
```
Then inspect endpoints:
```bash
curl -s http://127.0.0.1:8080/metrics | head      # Prometheus metrics
open http://127.0.0.1:8080/dashboard              # annotated MJPEG grid + per-stream table
curl -s -X POST http://127.0.0.1:8080/record -H 'content-type: application/json' \
     -d '{"stream": "cam_01", "seconds": 60}'     # annotated mp4 -> outputs/
curl -s http://127.0.0.1:8080/record/<job_id>     # job status
```

## Test & Measured Baseline
Run unit + FastAPI smoke tests:
```bash
pytest -v
```

Run ramp benchmark (step `30` is skipped with reason: farm provides 16 streams):
```bash
python benchmark/bench.py --ramp 4,8,16,30
```

Measured 4-stream CPU baseline (`results/bench_20261224.json`, 720p30, ONNX Runtime CPU):
- **Decoded / Dropped**: 111 frames decoded, 0 dropped (`5s` sample after `2s` warmup)
- **Batching**: `5.78` avg frames/batch
- **End-to-end latency**: `3500 ms` p50, `4850 ms` p95, `4970 ms` p99
- **CPU**: `114.9%` process CPU (multi-core)

## Deploy (Docker / Hugging Face Spaces / Render)
Build and run locally with Docker (starts internal `mediamtx` + synthetic `cam_01,cam_02` streams + FastAPI on `:7860`):
```bash
docker build -t rtsp-vision-pipeline .
docker run -p 7860:7860 -e RTSP_STREAMS=cam_01,cam_02 rtsp-vision-pipeline
```
- **Hugging Face Spaces (Docker SDK)**: set `sdk: docker` and `app_port: 7860` in the Space `README.md` frontmatter (requires HF PRO for Docker Spaces on `cpu-basic`; 2 vCPU comfortably demos `cam_01,cam_02`).
- **Render (Docker Web Service)**: deploy with `PORT` provided by Render (Starter+ tier recommended; 512 MB free tier is tight for ONNX + OpenCV + ffmpeg + MediaMTX).

## Notes & Licensing
- **License**: Released under **GNU AGPL-3.0** ([LICENSE](LICENSE)), matching Ultralytics YOLOv8n (`models/README.md`).
- **CPU-only ONNX Runtime**: `TensorRTBackend` logs an explicit fallback to ONNX Runtime CPU (`inference_backend=0.0`, `gpu_util=0.0`).
- **Backpressure**: per-stream bounded ring (depth 8, strict drop-oldest, per-stream counter); batcher pending queue overflow drops with logging + `batcher_dropped_total` and surfaces occupancy on `backpressure`.
- **Footage Licenses**: Sample rail footage (`cam_10`) is **CC BY 3.0** (`docs/footage_licenses.md`); synthetic streams (`cam_01..cam_09`, `cam_11..cam_16`) are generated locally via `ffmpeg`.
