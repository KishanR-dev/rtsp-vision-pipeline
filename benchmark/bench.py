#!/usr/bin/env python
"""Ramp benchmark: launch the pipeline with N streams, sample /metrics, record
per-step aggregate fps, p50/p95/p99 end-to-end latency, drops, batch sizes, CPU.

Usage: .venv/bin/python benchmark/bench.py --ramp 4,8,16,30 [--warmup 10] [--sample 20] [--port 8080]
Writes results/bench_<date>.json
"""
import argparse
import json
import os
import platform
import re
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def get(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read().decode()

def get_json(url):
    return json.loads(get(url))

def parse_metrics(text):
    """Return (gauges, counters, histograms). gauges/counters: {name{labels}: float}.
    histograms: {name: {le_label: count, '__inf__': total}}"""
    gauges, counters, histograms = {}, {}, {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = re.match(r'^([\w:]+)(\{([^}]*)\})? ([\d.eE+-]+)$', line)
        if not m:
            continue
        name, _, labels, val = m.groups()
        labels = labels or ""
        key = f"{name}{{{labels}}}"
        if name.startswith("# HELP"):
            continue
        if name.endswith("_bucket") and "le=" in labels:
            le = re.search(r'le="([^"]+)"', labels).group(1)
            histograms.setdefault(name.replace("_bucket", ""), {})[le] = float(val)
        elif name.endswith("_total") or name.endswith("_sum") or name.endswith("_count"):
            counters[key] = float(val)
        else:
            gauges[key] = float(val)
    return gauges, counters, histograms

def hist_quantile(hist, q):
    """Interpolated quantile from {le: cumulative_count} dict (ms buckets)."""
    items = []
    total = 0.0
    inf = None
    for le, cnt in hist.items():
        if le == "+Inf":
            inf = cnt
            continue
        items.append((float(le), cnt))
    if not items:
        return None
    items.sort()
    if inf is None:
        total = items[-1][1]
    else:
        total = inf
    if total == 0:
        return None
    target = q * total
    prev_le, prev_cnt = 0.0, 0.0
    for le, cnt in items:
        if cnt >= target:
            frac = (target - prev_cnt) / max(1e-9, cnt - prev_cnt)
            return prev_le + (le - prev_le) * min(1.0, frac)
        prev_le, prev_cnt = le, cnt
    return prev_le

def wait_ready(port, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            j = get_json(f"http://127.0.0.1:{port}/api/streams", )
            if j:
                return True
        except Exception:
            pass
        time.sleep(1)
    return False

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ramp", default="4,8,16,30")
    ap.add_argument("--warmup", type=float, default=10.0)
    ap.add_argument("--sample", type=float, default=20.0)
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--config", default="config/streams.yaml")
    args = ap.parse_args()
    import yaml
    with open(os.path.join(ROOT, args.config), "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    available = cfg["streams"]
    ramps = [int(x) for x in args.ramp.split(",") if x.strip()]
    results_dir = os.path.join(ROOT, "results")
    logs_dir = os.path.join(ROOT, "logs")
    os.makedirs(results_dir, exist_ok=True)
    os.makedirs(logs_dir, exist_ok=True)
    steps = []
    vpython = sys.executable
    import psutil
    for N in ramps:
        step = {"streams": N, "status": "ok"}
        need = [available[i] for i in range(N)] if N <= len(available) else None
        if need is None:
            step["status"] = "skipped"
            step["reason"] = (f"farm provides {len(available)} streams; "
                              f"{N - len(available)} more required - not available")
            steps.append(step)
            print(f"[bench] step N={N}: SKIPPED ({step['reason']})")
            continue
        cmd = [vpython, "-m", "src.main", "--config", args.config,
               "--streams", ",".join(need), "--port", str(args.port)]
        logf = open(os.path.join(logs_dir, f"bench_{N}.log"), "w", encoding="utf-8")
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=logf, stderr=subprocess.STDOUT)
        step["cmd"] = " ".join(cmd[1:])
        print(f"[bench] step N={N}: launching pipeline ({len(need)} streams)")
        if not wait_ready(args.port):
            step.update(status="failed", reason="pipeline never became ready")
            proc.terminate(); steps.append(step); print(f"[bench] step N={N}: FAILED"); continue
        time.sleep(args.warmup)
        g0, c0, h0 = parse_metrics(get(f"http://127.0.0.1:{args.port}/metrics"))
        pmon = psutil.Process(proc.pid)
        pmon.cpu_percent(None)
        cpu_samples, fps_series, lat_hist = [], [], None
        end = time.time() + args.sample
        fps_samples = []
        while time.time() < end:
            try:
                j = get_json(f"http://127.0.0.1:{args.port}/api/streams")
                fps_samples.append(sum(v["fps"] for k, v in j.items() if not k.startswith("_")))
            except Exception:
                pass
            time.sleep(1)
            cpu_samples.append(pmon.cpu_percent(None))
        g1, c1, h1 = parse_metrics(get(f"http://127.0.0.1:{args.port}/metrics"))
        # deltas
        def delta_counter(k):
            return c1.get(k, 0.0) - c0.get(k, 0.0)
        decoded_total = sum(v for k, v in c1.items() if k.startswith("frames_decoded_total{") for _ in (0,)) - \
                         sum(v for k, v in c0.items() if k.startswith("frames_decoded_total{") for _ in (0,))
        dropped_total = sum(v for k, v in c1.items() if k.startswith("dropped_frames_total{") for _ in (0,)) - \
                        sum(v for k, v in c0.items() if k.startswith("dropped_frames_total{") for _ in (0,))
        per_stream = {}
        for k, v in g1.items():
            m = re.match(r'^fps_per_stream\{stream=([\w]+)\}$', k)
            if m:
                per_stream[m.group(1)] = round(v, 2)
        hist = {}
        for le, cnt in h1.get("pipeline_latency_ms", {}).items():
            base = h0.get("pipeline_latency_ms", {}).get(le, 0.0)
            hist[le] = cnt - base
        p50 = hist_quantile(hist, 0.50)
        p95 = hist_quantile(hist, 0.95)
        p99 = hist_quantile(hist, 0.99)
        batch_hist = {}
        for le, cnt in h1.get("inference_batch_size", {}).items():
            batch_hist[le] = cnt - h0.get("inference_batch_size", {}).get(le, 0.0)
        total_b = sum(v for k, v in batch_hist.items() if k != "+Inf") + batch_hist.get("+Inf", 0.0)
        avg_batch = (sum(min(float(le), 16) * v for le, v in batch_hist.items() if le != "+Inf") /
                     max(1.0, total_b)) if total_b else 0.0
        step.update(
            status="ok",
            warmup_s=args.warmup,
            sample_s=args.sample,
            per_stream_fps=per_stream,
            aggregate_fps_last=sum(per_stream.values()),
            aggregate_fps_avg_during_sample=round(sum(fps_samples) / len(fps_samples), 1) if fps_samples else None,
            frames_decoded_delta=int(decoded_total),
            frames_dropped_delta=int(dropped_total),
            latency_p50_ms=round(p50, 1) if p50 is not None else None,
            latency_p95_ms=round(p95, 1) if p95 is not None else None,
            latency_p99_ms=round(p99, 1) if p99 is not None else None,
            inference_batches=int(delta_counter("inference_calls_total")),
            avg_batch_size=round(avg_batch, 2),
            process_cpu_percent_avg=round(sum(cpu_samples) / max(1, len(cpu_samples)), 1),
        )
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        logf.close()
        print(f"[bench] step N={N}: aggregate fps last={step['aggregate_fps_last']} avg={step['aggregate_fps_avg_during_sample']}, "
              f"p50/p95/p99={step['latency_p50_ms']}/{step['latency_p95_ms']}/{step['latency_p99_ms']} ms, "
              f"drops={step['frames_dropped_delta']}, cpu~{step['process_cpu_percent_avg']}%")
        steps.append(step)
    out = {
        "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "host": platform.node(),
        "python": sys.version.split()[0],
        "config": args.config,
        "available_streams": available,
        "note_30": ("farm provides " + str(len(available)) + " streams; 30 not achievable on this farm"),
        "steps": steps,
    }
    fn = os.path.join(results_dir, f"bench_{time.strftime('%Y%m%d')}.json")
    with open(fn, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print(f"[bench] wrote {fn}")

if __name__ == "__main__":
    main()
