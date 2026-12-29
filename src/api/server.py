"""FastAPI observability + dashboard + recording on :8080."""
import os
import threading
import time
import uuid

import cv2
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from prometheus_client import generate_latest
from pydantic import BaseModel


class Ctx:
    def __init__(self, states, metrics, batcher, cfg, stop):
        self.states = states
        self.metrics = metrics
        self.batcher = batcher
        self.cfg = cfg
        self.stop = stop
        self.jobs = {}
        self.out_dir = cfg.get("recording", {}).get("out_dir", "outputs")
        os.makedirs(self.out_dir, exist_ok=True)


class RecordReq(BaseModel):
    stream: str
    seconds: int = 60


class RecordJob:
    def __init__(self, ctx, stream, seconds):
        self.id = uuid.uuid4().hex[:12]
        self.stream = stream
        self.seconds = seconds
        self.file = os.path.join(ctx.out_dir, f"rec_{stream}_{int(time.time())}.mp4")
        self.status = "recording"
        self.started = time.time()
        self.frames = 0
        self.thread = threading.Thread(target=self._worker, daemon=True, name=f"record-{stream}")

    def start(self, ctx):
        self._ctx = ctx
        self.thread.start()

    def _worker(self):
        ctx = self._ctx
        st = ctx.states[self.stream]
        W, H = ctx.cfg["frames"]["width"], ctx.cfg["frames"]["height"]
        fps = ctx.cfg.get("recording", {}).get("fps", 30)
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(self.file, fourcc, fps, (W, H))
        if not writer.isOpened():
            self.status = "failed: VideoWriter could not open output"
            return
        start = time.time()
        last_ts = 0.0
        while time.time() - start < self.seconds and not ctx.stop.is_set():
            if st.rec_ring:
                ann = st.rec_ring[-1]
                ts = st.last_annotated_ts
                if ts != last_ts and ann is not None:
                    writer.write(ann)
                    last_ts = ts
                    self.frames += 1
            time.sleep(1.0 / fps)
        writer.release()
        self.status = "done"


def _dashboard_html(cams, port):
    figs = "".join(
        f'<figure><img src="/stream/{c}/mjpeg" alt="{c}" loading="lazy"><figcaption>{c}</figcaption></figure>'
        for c in cams
    )
    return """
<!doctype html><html><head><meta charset="utf-8"><title>rtsp-vision-pipeline</title>
<style>
body{font-family:system-ui,Segoe UI,sans-serif;background:#101418;color:#e6edf3;margin:24px}
h1{margin:0 0 4px;font-size:22px} small{color:#8b949e}
.meta{color:#8b949e;font:12px ui-monospace,monospace;margin-bottom:16px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:10px}
figure{margin:0;background:#000;border:1px solid #30363d;border-radius:8px;overflow:hidden}
img{width:100%;display:block}
figcaption{padding:5px 10px;font:12px ui-monospace,monospace;color:#7ee787}
table{border-collapse:collapse;font:12px ui-monospace,monospace;margin-top:18px}
th,td{border:1px solid #30363d;padding:3px 10px;text-align:right}
th:first-child,td:first-child{text-align:left}
</style></head><body>
<h1>rtsp-vision-pipeline <small>__COUNT__ streams - YOLOv8n ONNX (CPU) - micro-batch 16/15ms</small></h1>
<p class="meta">annotated frames via RTSP/TCP farm :8554 - refresh metrics every 2 s</p>
<div class="grid">__FIGS__</div>
<h2>Per-stream metrics</h2>
<table id="t"><thead><tr><th>stream</th><th>fps</th><th>decoded</th><th>dropped</th><th>lat_ms(e2e)</th><th>dets</th><th>reconnects</th></tr></thead><tbody></tbody></table>
<script>
async function tick(){try{const r=await fetch('/api/streams');const j=await r.json();
const b=document.querySelector('#t tbody');
b.innerHTML=Object.entries(j).filter(([c])=>!c.startsWith('_')).map(([c,s])=>
 '<tr><td>'+c+'</td><td>'+s.fps.toFixed(1)+'</td><td>'+s.decoded+'</td><td>'+s.dropped+'</td><td>'+s.latency_ms_last.toFixed(0)+'</td><td>'+s.dets+'</td><td>'+s.reconnects+'</td></tr>').join('');
}catch(e){}}
setInterval(tick,2000);tick();
</script></body></html>""".replace("__FIGS__", figs).replace("__COUNT__", str(len(cams)))


def create_app(ctx):
    app = FastAPI(title="rtsp-vision-pipeline", version="0.1.0")

    @app.get("/")
    def root():
        return RedirectResponse("/dashboard")

    @app.get("/metrics")
    def metrics():
        return PlainTextResponse(generate_latest(), media_type="text/plain; version=0.0.4")

    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard():
        return _dashboard_html(list(ctx.states.keys()), ctx.cfg["api"]["port"])

    @app.get("/stream/{cam}/mjpeg")
    async def mjpeg(cam: str):
        if cam not in ctx.states:
            raise HTTPException(404, f"unknown stream {cam}")
        import asyncio as aio

        async def gen():
            st = ctx.states[cam]
            while not ctx.stop.is_set():
                frame = st.last_annotated
                if frame is not None:
                    ok, jpg = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
                    if ok:
                        data = jpg.tobytes()
                        yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                              b"%d\r\n\r\n" % len(data) + data + b"\r\n")
                await aio.sleep(0.1)   # cap MJPEG at ~10 fps per stream

        from fastapi.responses import StreamingResponse
        return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame")

    @app.get("/api/streams")
    def api_streams():
        out = {}
        for c, st in ctx.states.items():
            out[c] = {
                "fps": round(st.fps(2.0), 2),
                "decoded": st.frames_decoded,
                "dropped": st.dropped,
                "latency_ms_last": round(st.latency_ms_last, 1),
                "dets": len(st.last_dets),
                "reconnects": st.reconnects,
            }
        batcher = ctx.batcher
        out["_batcher"] = {"batches": batcher.batches,
                           "last_batch_size": batcher.last_batch_size,
                           "pending_dropped": batcher.pending_dropped,
                           "backpressure": round(batcher.backpressure(), 3),
                           "backpressured": batcher.is_backpressured()}
        return out

    @app.post("/record")
    def record(req: RecordReq):
        if req.stream not in ctx.states:
            raise HTTPException(404, f"unknown stream {req.stream}")
        rec = ctx.cfg.get("recording", {})
        lo = rec.get("min_seconds", 60)
        hi = rec.get("max_seconds", 90)
        secs = min(max(req.seconds or lo, lo), hi)
        job = RecordJob(ctx, req.stream, secs)
        job.start(ctx)
        ctx.jobs[job.id] = job
        return {"job": job.id, "stream": job.stream, "seconds": secs, "file": job.file, "status": "recording"}

    @app.get("/record/{job_id}")
    def record_status(job_id: str):
        job = ctx.jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "unknown job")
        size = os.path.getsize(job.file) if os.path.exists(job.file) else 0
        return {"job": job.id, "stream": job.stream, "seconds": job.seconds,
                "status": job.status, "frames": job.frames, "file": job.file, "size_bytes": size}

    @app.get("/record")
    def record_list():
        return [ {"job": j.id, "stream": j.stream, "status": j.status, "file": j.file} for j in ctx.jobs.values() ]

    return app
