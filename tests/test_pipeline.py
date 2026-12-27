"""Comprehensive unit and integration tests for RTSP vision pipeline Red-Team remediation."""
import time
import threading
import numpy as np
import pytest
from src.batch.batcher import MicroBatcher
from src.ingest.ingest import RTSPIngest, StreamState
from src.obs.metrics import Metrics
from src.api.server import create_app, Ctx

def test_micro_batcher_drop_logging():
    dropped_calls = []
    batch_called = []
    
    def dummy_infer(frames):
        return [[(0,0,10,10,0.9,0)] for _ in frames], 0.0, 0.1

    batcher = MicroBatcher(max_batch=2, max_wait_ms=50, infer_fn=dummy_infer, on_publish=lambda *a: None, pending_cap=2)
    
    # Fill pending queue beyond cap to test drop logging / surfacing
    batcher.submit("cam1", np.zeros((10,10,3), dtype=np.uint8), 0.0, 0.0)
    batcher.submit("cam1", np.zeros((10,10,3), dtype=np.uint8), 0.0, 0.0)
    batcher.submit("cam1", np.zeros((10,10,3), dtype=np.uint8), 0.0, 0.0) # triggers drop
    
    assert batcher.pending_dropped >= 1

def test_stream_state_fps():
    st = StreamState("cam_test", 8)
    assert st.fps() == 0.0
    now = time.time()
    st.published_ts.append(now - 1.0)
    st.published_ts.append(now)
    assert st.fps() > 0.0

def test_api_server_smoke(tmp_path):
    metrics = Metrics()
    states = {"cam_01": StreamState("cam_01", 8)}
    metrics.register_stream("cam_01")
    class DummyBatcher:
        batches = 1
        last_batch_size = 1
        pending_dropped = 0
        def backpressure(self):
            return 0.0
        def is_backpressured(self):
            return False
    dummy_batcher = DummyBatcher()
    cfg = {"api": {"port": 8080}, "frames": {"width": 1280, "height": 720}, "recording": {"out_dir": str(tmp_path)}}
    stop = threading.Event()
    ctx = Ctx(states=states, metrics=metrics, batcher=dummy_batcher, cfg=cfg, stop=stop)
    app = create_app(ctx)
    from fastapi.testclient import TestClient
    client = TestClient(app)
    r = client.get("/api/streams")
    assert r.status_code == 200
    data = r.json()
    assert "cam_01" in data
    assert data["_batcher"]["batches"] == 1

    rm = client.get("/metrics")
    assert rm.status_code == 200
    assert "streams_active" in rm.text

    rd = client.get("/dashboard")
    assert rd.status_code == 200
    assert "rtsp-vision-pipeline" in rd.text

    rr = client.post("/record", json={"stream": "cam_01", "seconds": 60})
    assert rr.status_code == 200
    job_id = rr.json()["job"]
    stop.set()  # signal RecordJob worker to exit cleanly
    rs = client.get(f"/record/{job_id}")
    assert rs.status_code == 200
    assert rs.json()["stream"] == "cam_01"
