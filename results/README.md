# Benchmark Results

- `bench_20261224.json`: Measured 4-stream (`cam_01..cam_04`, 720p30) CPU baseline on ONNX Runtime (`intra_op=4`, `inter_op=1`, batch max 16 / 15 ms).
  - `frames_decoded_delta`: `111`, `frames_dropped_delta`: `0`
  - `avg_batch_size`: `5.78`
  - `latency_p50_ms`: `3500.0`, `latency_p95_ms`: `4850.0`, `latency_p99_ms`: `4970.0`
  - `process_cpu_percent_avg`: `114.9`%

Earlier snapshots from `2026-12-26`/`2026-12-27` (recorded prior to implementing `TensorRTBackend.__call__`, where inference batches stayed at `0`) were removed to avoid misleading baseline numbers.

Run a fresh ramp benchmark against an active RTSP farm:
```bash
python benchmark/bench.py --ramp 4,8,16,30 --warmup 10 --sample 20
```
