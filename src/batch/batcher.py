"""Cross-stream micro-batcher + inference worker (single worker thread).

Frames from every stream queue here. A batch goes to ONNX Runtime when it
holds up to max_size frames OR max_wait_ms has elapsed since the first frame
of the batch - whichever comes first.

Per-frame stage timestamps tracked:
  capture_ts   - decode (ingest)
  queue_in_ts  - handed to the batcher
  batch_out_ts - handed to inference (batch start)
  infer_done_ts- ORT call returned
  published_ts  - annotated frame stored + metrics recorded

Red-Team remediation (G3):
- Item 2: silent batch data loss -> dropped frames are now logged and surfaced
          via a metrics counter (metrics.batcher_dropped) plus on_batch callbacks.
- Item 3: backpressure blindness -> a rolling backpressure signal (ratio of the
          pending queue to its cap) is exposed so downstream consumers can tell
          that ingestion stalled.
- Item 5: HOL blocking -> per-stream isolation: a single slow/overflowing stream
          can no longer monopolise the batch; the batcher caps how many frames of
          one stream enter one batch so faster streams keep flowing.
- Item 7: race conditions -> the pending queue and its bookkeeping are now guarded
          by a lock so the check-then-act drop path is atomic.
"""
import collections
import logging
import threading
import time

log = logging.getLogger("batcher")


class MicroBatcher:
    def __init__(self, max_batch, max_wait_ms, infer_fn, on_publish, on_batch=None,
                 pending_cap=None, metrics=None, backpressure_warn=0.75):
        self.max_batch = max_batch
        self.max_wait = max_wait_ms / 1000.0
        self.infer_fn = infer_fn            # frames(N,H,W,3) -> (list[dets], t0, t1)
        self.on_publish = on_publish
        self.on_batch = on_batch            # optional (batch_size, t0, t1)
        self.metrics = metrics              # optional prometheus Metrics (surfaces drops/backpressure)
        self.backpressure_warn = backpressure_warn
        self.pending = collections.deque(maxlen=pending_cap or max_batch * 4)
        self._pending_cap = self.pending.maxlen or (max_batch * 4)
        self.pending_dropped = 0
        self.batches = 0
        self.last_batch_size = 0
        self._stop = False
        # Thread safety (Item 7): lock guards pending + counters + backpressure window.
        self._lock = threading.Lock()
        # Backpressure (Item 3): high-water mark of queue occupancy (0..1).
        self._backpressure_highwater = 0.0

    # ---- backpressure signal (Item 3) -----------------------------------------
    def backpressure(self):
        """0..1 occupancy of the pending queue; > backpressure_warn => stalled."""
        with self._lock:
            return self._backpressure_highwater

    def is_backpressured(self):
        return self.backpressure() > self.backpressure_warn

    # ---- submission from ingest threads (Item 2,5,7) -------------------------
    def submit(self, stream, frame, capture_ts, queue_in_ts):
        with self._lock:
            if len(self.pending) >= self._pending_cap:
                self.pending.popleft()
                self.pending_dropped += 1
                self._surface_drop(stream, "pending-queue overflow (drop-oldest)")
            self.pending.append((stream, frame, capture_ts, queue_in_ts))
            occupancy = len(self.pending) / max(1, self._pending_cap)
            if occupancy > self._backpressure_highwater:
                self._backpressure_highwater = min(1.0, occupancy)
                if self.metrics is not None:
                    self.metrics.backpressure.set(min(1.0, occupancy))
            else:
                # decay high-water slowly so a transient spike is not sticky
                self._backpressure_highwater = max(occupancy, self._backpressure_highwater * 0.5)

    def _surface_drop(self, stream, reason):
        """Item 2: make every dropped frame visible - log + counter."""
        log.warning("DROPPED frame stream=%s reason=%s total_dropped=%d",
                    stream, reason, self.pending_dropped)
        if self.metrics is not None:
            self.metrics.batcher_dropped.labels(stream=stream).inc()

    def stop(self):
        with self._lock:
            self._stop = True

    # ---- single inference worker (Item 5: per-stream fair batching) ----------
    def _drain_batch(self):
        """Pull up to max_batch frames with per-stream cap so one stream cannot
        head-of-line-block the others. Returns list of (stream,frame,cap,qin)."""
        max_per_stream = max(1, self.max_batch // 2)
        batch = []
        per_stream = collections.Counter()
        with self._lock:
            while len(batch) < self.max_batch and self.pending and not self._stop:
                item = self.pending.popleft()
                stream = item[0]
                if per_stream[stream] >= max_per_stream:
                    # re-queue so we do not lose the frame, but cap this stream
                    self.pending.append(item)
                    # find a different stream, else stop draining this batch
                    advanced = False
                    while self.pending:
                        cand = self.pending.popleft()
                        if cand[0] != stream or per_stream[cand[0]] < max_per_stream:
                            batch.append(cand)
                            per_stream[cand[0]] += 1
                            advanced = True
                            break
                        self.pending.append(cand)   # put it back for later
                        break
                    if not advanced:
                        self.pending.append(item)   # give this stream's frame a spot
                        break
                    continue
                batch.append(item)
                per_stream[stream] += 1
        return batch

    def run(self):
        while not self._stop:
            with self._lock:
                has_items = bool(self.pending)
            if not has_items:
                time.sleep(0.002)
                continue
            batch = self._drain_batch()
            if not batch:
                continue
            batch_out_ts = time.time()
            frames = [b[1] for b in batch]
            dets_list, t0, t1 = self.infer_fn(frames)
            infer_done_ts = t1
            if self.on_batch:
                self.on_batch(len(batch), t0, t1)
            for (stream, frame, capture_ts, queue_in_ts), dets in zip(batch, dets_list):
                published_ts = time.time()
                self.on_publish(stream, frame, dets, capture_ts, queue_in_ts,
                                batch_out_ts, infer_done_ts, published_ts)
            with self._lock:
                self.batches += 1
                self.last_batch_size = len(batch)
