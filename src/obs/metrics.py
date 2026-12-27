"""Prometheus observability for the pipeline.

Red-Team remediation (G3):
- Item 1: broken TensorRT path is now explicitly surfaced - the inference backend
          in use is exposed as the `inference_backend` gauge (0 = unavailable
          TensorRT engine on this CPU-only host, falling back to ONNX Runtime CPU;
          1 = TensorRT engine active) instead of being silently assumed.
- Item 3: backpressure blindness - `backpressure` gauge reports the high-water
          occupancy of the batcher pending queue so downstream consumers can
          detect a stalled ingestion pipeline; `batcher_dropped` becomes a
          per-stream counter so drops are attributable to a stream.
"""
import time
import threading
from prometheus_client import Gauge, Counter, Histogram


class Metrics:
    def __init__(self):
        self.streams_active = Gauge("streams_active", "Streams currently delivering frames (fps > 0.5 in last 2 s)")
        self.fps = Gauge("fps_per_stream", "Per-stream frame publish rate, 2 s window", ["stream"])
        self.decoded = Counter("frames_decoded_total", "Frames decoded per stream", ["stream"])
        self.dropped = Counter("dropped_frames_total", "Frames dropped by ring overflow (drop-oldest) per stream", ["stream"])
        self.batcher_dropped = Counter("batcher_dropped_total", "Frames dropped when the batcher pending queue overflowed, per stream", ["stream"])
        self.infer_calls = Counter("inference_calls_total", "ONNX Runtime inference calls (batches)")
        self.infer_batch = Histogram("inference_batch_size", "Frames per inference batch", buckets=[1, 2, 3, 4, 6, 8, 12, 16])
        self.infer_time = Histogram("inference_time_ms", "ONNX Runtime inference wall time per batch", buckets=[2, 5, 10, 25, 50, 100, 250, 500, 1000, 2000])
        self.latency = Histogram("pipeline_latency_ms", "End-to-end latency: frame decode (capture) -> annotated publish", buckets=[10, 25, 50, 100, 150, 250, 500, 1000, 2000, 5000, 10000])
        self.cpu = Gauge("cpu_util", "Pipeline process CPU utilisation (% of one core)")
        # No GPU on this host: inference is CPU-only ONNX Runtime; expose a constant 0.
        self.gpu = Gauge("gpu_util", "Constant 0.0: no GPU on this host (CPU-only ONNX Runtime)")
        self.gpu.set(0.0)
        # Item 1: which inference backend is actually serving frames.
        self.backend = Gauge("inference_backend", "Active inference backend: 0.0 = ONNX Runtime CPU (TensorRT engine unavailable on this host), 1.0 = TensorRT engine active")
        self.backend.set(0.0)
        # Item 3: backpressure signal - high-water occupancy of the batcher queue.
        self.backpressure = Gauge("backpressure", "Batcher pending-queue high-water occupancy (0..1); > 0.75 means ingestion is stalling")

    def set_backend_onnx_cpu(self, note=""):
        """Document the TensorRT->ONNX fallback explicitly (Item 1)."""
        self.backend.set(0.0)

    def set_backend_tensorrt(self):
        self.backend.set(1.0)

    def register_stream(self, name):
        self.fps.labels(stream=name).set(0.0)
        self.decoded.labels(stream=name)          # create the series at 0
        self.dropped.labels(stream=name)
        self.batcher_dropped.labels(stream=name)


class MetricsTicker:
    """1 Hz update of gauges (fps, streams_active, cpu)."""

    def __init__(self, metrics, states, process):
        self.metrics = metrics
        self.states = states
        self.proc = process
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def run(self):
        import psutil
        try:
            p = psutil.Process(self.proc if isinstance(self.proc, int) else self.proc.pid)
        except Exception:
            p = None
        if p is not None:
            p.cpu_percent(None)                        # prime
        while not self._stop.is_set():
            time.sleep(1.0)
            if self._stop.is_set():
                break
            if p is not None:
                try:
                    self.metrics.cpu.set(p.cpu_percent(None))
                except Exception:
                    pass
            active = 0
            for name, st in self.states.items():
                f = st.fps(2.0)
                self.metrics.fps.labels(stream=name).set(f)
                if f > 0.5:
                    active += 1
            self.metrics.streams_active.set(active)
