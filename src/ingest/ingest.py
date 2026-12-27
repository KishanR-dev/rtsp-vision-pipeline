"""Per-stream RTSP ingestion with thread supervision and robustness.

One ffmpeg subprocess per stream decodes RTSP into a raw BGR24 pipe; a reader
thread feeds a BOUNDED per-stream ring buffer (strict drop-oldest on
overflow, per-stream drop counter) and hands the oldest undelivered frame to
the cross-stream micro-batcher.
"""
import collections
import logging
import os
import subprocess
import time
import numpy as np

log = logging.getLogger("ingest")


class StreamState:
    __slots__ = (
        "name", "ring", "frames_decoded", "dropped", "alive", "reconnects",
        "last_annotated", "last_annotated_ts", "last_dets", "latency_ms_last",
        "published_ts", "rec_ring",
    )

    def __init__(self, name, ring_depth):
        self.name = name
        self.ring = collections.deque(maxlen=ring_depth)   # BOUNDED ring
        self.frames_decoded = 0
        self.dropped = 0                                     # per-stream drop counter
        self.alive = True
        self.reconnects = 0
        self.last_annotated = None
        self.last_annotated_ts = 0.0
        self.last_dets = []
        self.latency_ms_last = 0.0
        self.published_ts = collections.deque(maxlen=8192)   # publish timestamps (fps window)
        self.rec_ring = collections.deque(maxlen=240)        # annotated frames for /record

    def fps(self, window=2.0):
        ts = self.published_ts
        if len(ts) < 2:
            return 0.0
        now = ts[-1]
        return sum(1 for t in ts if now - t <= window) / window


class RTSPIngest:
    """ffmpeg rawvideo-pipe decode loop for one RTSP stream with thread supervision."""

    def __init__(self, name, host, port, width, height, ring_depth, on_frame, on_drop):
        self.name = name
        self.url = f"rtsp://{host}:{port}/{name}"
        self.width, self.height = width, height
        self.fsize = width * height * 3
        self.on_frame = on_frame          # (name, frame, capture_ts, queue_in_ts)
        self.on_drop = on_drop            # () called once per dropped frame
        self.state = StreamState(name, ring_depth)
        self.proc = None
        self.fd = None

    def _spawn(self):
        log.info("%s: spawning ffmpeg for %s", self.name, self.url)
        try:
            self.proc = subprocess.Popen(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error",
                    "-rtsp_transport", "tcp", "-i", self.url,
                    "-f", "rawvideo", "-pix_fmt", "bgr24", "-an", "-sn", "pipe:1",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
            self.fd = self.proc.stdout.fileno()
        except Exception as e:
            log.error("%s: failed to spawn ffmpeg: %s", self.name, e)
            self.proc = None
            self.fd = None

    def _shutdown_ffmpeg(self):
        if self.proc is not None:
            try:
                if self.proc.poll() is None:
                    self.proc.terminate()
                    self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.proc = None
        self.fd = None

    def _read_frame(self):
        if self.fd is None:
            return None
        buf = bytearray()
        while len(buf) < self.fsize:
            try:
                chunk = os.read(self.fd, self.fsize - len(buf))
                if not chunk:
                    return None
                buf += chunk
            except Exception:
                return None
        return np.frombuffer(bytes(buf), dtype=np.uint8).reshape(self.height, self.width, 3).copy()

    def run(self, stop_event):
        self._spawn()
        consecutive_errors = 0
        while not stop_event.is_set() and self.state.alive:
            if self.fd is None:
                self._shutdown_ffmpeg()
                self.state.reconnects += 1
                consecutive_errors += 1
                backoff = min(10.0, 0.5 * (2 ** min(consecutive_errors, 5)))
                log.warning("%s: ffmpeg pipe unavailable, reconnect #%d with backoff %.1fs", self.name, self.state.reconnects, backoff)
                for _ in range(int(backoff * 10)):
                    if stop_event.is_set():
                        break
                    time.sleep(0.1)
                if stop_event.is_set():
                    break
                self._spawn()
                continue

            frame = self._read_frame()
            if frame is None:
                self._shutdown_ffmpeg()
                self.state.reconnects += 1
                consecutive_errors += 1
                backoff = min(10.0, 0.5 * (2 ** min(consecutive_errors, 5)))
                log.warning("%s: pipe closed, reconnect #%d with backoff %.1fs", self.name, self.state.reconnects, backoff)
                for _ in range(int(backoff * 10)):
                    if stop_event.is_set():
                        break
                    time.sleep(0.1)
                if stop_event.is_set():
                    break
                self._spawn()
                continue

            consecutive_errors = 0
            capture_ts = time.time()
            self.state.frames_decoded += 1
            ring = self.state.ring
            if len(ring) == ring.maxlen:
                ring.popleft()               # strict drop-oldest on overflow
                self.state.dropped += 1
                self.on_drop()
            ring.append(frame)
            oldest = ring.popleft()
            try:
                self.on_frame(self.name, oldest, capture_ts, time.time())
            except Exception as e:
                log.error("%s: error in on_frame callback: %s", self.name, e)
        self._shutdown_ffmpeg()
