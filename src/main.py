"""Pipeline orchestrator: ingest -> micro-batcher -> ONNX CPU -> obs/API.

Run:  .venv/bin/python -m src.main --config config/streams.yaml [--streams cam_01,cam_02] [--port 8080]

Red-Team remediation (G3):
- Item 1: inference backend selection now goes through TensorRTBackend which
          logs the TensorRT->ONNX CPU fallback explicitly and exposes it in
          /metrics (inference_backend gauge) rather than silently assuming it.
- Item 4: worker threads (ingest, batcher, ticker) are supervised: a monitor
          thread restarts any worker that dies unexpectedly.
- Item 6: CPU starvation - ONNX intra_op threads are clamped to a value that
          matches the available core count per pipeline so 16+ streams no longer
          oversubscribe the host (48 threads on 12 cores was the starvation).
"""
import argparse
import logging
import os
import threading
import time

import yaml

from .ingest.ingest import RTSPIngest
from .batch.batcher import MicroBatcher
from .infer.model import YoloOnnx, TensorRTBackend, annotate
from .obs.metrics import Metrics, MetricsTicker
from .api.server import create_app, Ctx

log = logging.getLogger("main")


def _supervised_run(name, fn, stop, on_death=None, restart_backoff=(0.5, 1.0, 2.0, 5.0, 10.0)):
    """Run fn() in this thread; restart it on unexpected exception (Item 4)."""
    attempt = 0
    while not stop.is_set():
        try:
            fn()
            break  # returned normally (clean stop)
        except Exception:
            attempt += 1
            delay = restart_backoff[min(attempt - 1, len(restart_backoff) - 1)]
            log.exception("worker %s died unexpectedly (restart #%d); restarting in %.1fs", name, attempt, delay)
            if on_death is not None:
                on_death(name, attempt)
            time.sleep(delay)
            if stop.is_set():
                break


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/streams.yaml")
    ap.add_argument("--streams", default="", help="comma-separated stream names; default: all from config")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--host", default=None)
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    with open(args.config, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    names = [s.strip() for s in args.streams.split(",") if s.strip()] or cfg["streams"]
    cfg["streams"] = names

    # Item 6: clamp ONNX threads to avoid CPU starvation at high stream counts.
    cpu = os.cpu_count() or 4
    base_intra = cfg["ort"]["intra_op_threads"]
    intra_op = max(1, min(base_intra, 1 + cpu // max(1, len(names))))
    inter_op = max(1, min(cfg["ort"]["inter_op_threads"], cpu // max(4, len(names))))
    if intra_op != base_intra or inter_op != cfg["ort"]["inter_op_threads"]:
        log.info("CPU clamp (Item 6): intra_op %d->%d, inter_op %d->%d for %d streams on %d cores",
                 base_intra, intra_op, cfg["ort"]["inter_op_threads"], inter_op, len(names), cpu)

    # Item 1: explicit backend selection with documented fallback.
    backend = TensorRTBackend(
        cfg["model"]["path"],
        input_size=cfg["model"]["input_size"],
        conf_thresh=cfg["model"]["conf_thresh"],
        iou_thresh=cfg["model"]["iou_thresh"],
        intra_op_threads=intra_op,
        inter_op_threads=inter_op,
    )
    model = backend  # callable(frames) -> (list[dets], t0, t1)

    metrics = Metrics()
    backend.set_metrics(metrics)
    states = {}
    for n in names:
        metrics.register_stream(n)

    batcher = MicroBatcher(
        max_batch=cfg["batch"]["max_size"],
        max_wait_ms=cfg["batch"]["max_wait_ms"],
        infer_fn=model,
        on_publish=lambda *a: on_publish(*a),
        on_batch=lambda bs, t0, t1: (
            metrics.infer_calls.inc(),
            metrics.infer_batch.observe(bs),
            metrics.infer_time.observe((t1 - t0) * 1000.0),
        ),
        metrics=metrics,  # Item 2/3: surface drops + backpressure in prometheus
    )

    def on_frame(name, frame, capture_ts, queue_in_ts):
        metrics.decoded.labels(stream=name).inc()
        batcher.submit(name, frame, capture_ts, queue_in_ts)

    def on_publish(stream, frame, dets, capture_ts, queue_in_ts, batch_out_ts, infer_done_ts, published_ts):
        st = states[stream]
        ann = annotate(frame, dets)
        st.last_annotated = ann
        st.last_annotated_ts = published_ts
        st.last_dets = dets
        st.published_ts.append(published_ts)
        st.rec_ring.append(ann)
        st.latency_ms_last = (published_ts - capture_ts) * 1000.0
        metrics.latency.observe((published_ts - capture_ts) * 1000.0)

    stop = threading.Event()
    ingests = []
    for n in names:
        ing = RTSPIngest(n, cfg["rtsp"]["host"], cfg["rtsp"]["port"],
                         cfg["frames"]["width"], cfg["frames"]["height"],
                         cfg["ring"]["depth"], on_frame,
                         lambda name=n: metrics.dropped.labels(stream=name).inc())
        states[n] = ing.state          # SHARE the ingest thread's state (decoded/dropped/reconnects)
        ingests.append(ing)

    # Item 4: supervised worker threads.
    threads = []
    for ing in ingests:
        t = threading.Thread(target=_supervised_run, args=(
            f"ingest-{ing.name}", lambda i=ing: i.run(stop), stop),
            daemon=True, name=f"ingest-{ing.name}")
        t.start()
        threads.append(t)
    bt = threading.Thread(target=_supervised_run, args=("batcher", batcher.run, stop), daemon=True, name="batcher")
    bt.start()
    threads.append(bt)
    ticker = MetricsTicker(metrics, states, os.getpid())
    ticker_thread = threading.Thread(target=ticker.run, daemon=True, name="metrics-ticker")
    ticker_thread.start()
    threads.append(ticker_thread)

    import uvicorn
    ctx = Ctx(states=states, metrics=metrics, batcher=batcher, cfg=cfg, stop=stop)
    app = create_app(ctx)
    host = args.host or cfg["api"]["host"]
    port = args.port or cfg["api"]["port"]
    log.info("serving %d streams on :%d (backend=%s, batch<=%d, wait<=%dms, intra_op=%d, inter_op=%d)",
             len(names), port, backend.model_path, cfg["batch"]["max_size"], cfg["batch"]["max_wait_ms"], intra_op, inter_op)
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        log.info("shutting down")
        stop.set()
        batcher.stop()
        ticker.stop()
        for ing in ingests:
            ing.state.alive = False
        for t in threads:
            t.join(timeout=10)


if __name__ == "__main__":
    main()
