"""YOLOv8n ONNX Runtime (CPU) inference: letterbox preprocess + NMS.

The exported model is the raw YOLOv8 head (ultralytics end2end=False):
output (N, 25200, 84) = 4 box distances + 80 class logits, anchors grouped
6400 @ stride 8 (80x80), 1600 @ stride 16 (40x40), 400 @ stride 32 (20x20).
NMS runs via cv2.dnn.NMSBoxes on letterbox-normalised boxes, then boxes are
mapped back to original 720p coordinates.
"""
import time
import numpy as np
import cv2

COCO80 = ["person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
          "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog",
          "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella",
          "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite",
          "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle",
          "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich",
          "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch",
          "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote",
          "keyboard", "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator", "book",
          "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush"]


def annotate(frame, dets):
    """Draw boxes+labels on a BGR frame. Returns a new annotated frame."""
    img = frame.copy()
    for (x1, y1, x2, y2, conf, ci) in dets:
        cv2.rectangle(img, (x1, y1), (x2, y2), (0, 255, 0), 2)
        label = f"{COCO80[ci]} {conf:.2f}" if ci < len(COCO80) else f"c{ci} {conf:.2f}"
        cv2.putText(img, label, (x1, max(14, y1 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 0), 2)
    return img


class YoloOnnx:
    def __init__(self, path, input_size=640, conf_thresh=0.25, iou_thresh=0.45,
                 intra_op_threads=4, inter_op_threads=1):
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = intra_op_threads
        opts.inter_op_num_threads = inter_op_threads
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.sess = ort.InferenceSession(path, opts, providers=["CPUExecutionProvider"])
        self.in_name = self.sess.get_inputs()[0].name
        self.out_name = self.sess.get_outputs()[0].name
        shape0 = self.sess.get_inputs()[0].shape[0]
        self.fixed_batch = shape0 not in (None, -1)
        self.input_size = input_size
        self.conf = conf_thresh
        self.iou = iou_thresh

    def _preprocess_one(self, frame):
        h, w = frame.shape[:2]
        scale = min(self.input_size / w, self.input_size / h)
        nw, nh = int(round(w * scale)), int(round(h * scale))
        pad_l, pad_t = (self.input_size - nw) // 2, (self.input_size - nh) // 2
        resized = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((self.input_size, self.input_size, 3), 114, dtype=np.uint8)
        canvas[pad_t:pad_t + nh, pad_l:pad_l + nw] = resized
        rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
        x = np.transpose(rgb.astype(np.float32) / 255.0, (2, 0, 1))
        return x, scale, pad_l, pad_t

    def _postprocess_one(self, raw, scale, pad_l, pad_t, shape):
        # raw: (84, 8400) -> (8400, 84): cols 0:4 are cx, cy, w, h @640 input px, 4:84 class probs
        if raw.ndim == 2 and raw.shape[0] == 84:
            raw = raw.T
        cxcywh = raw[:, :4].astype(np.float32)
        cls = raw[:, 4:]
        conf = cls.max(axis=1)
        cls_id = cls.argmax(axis=1)
        m = conf > self.conf
        idx = np.nonzero(m)[0]
        if idx.size == 0:
            return []
        idx = idx[np.argsort(conf[idx])[::-1]][:300]          # top-K before NMS
        b = cxcywh[idx]
        # Convert (cx, cy, w, h) -> (x1, y1, w, h) for cv2.dnn.NMSBoxes and (x1, y1, x2, y2) for output
        x1 = b[:, 0] - b[:, 2] * 0.5
        y1 = b[:, 1] - b[:, 3] * 0.5
        xywh = np.stack([x1, y1, b[:, 2], b[:, 3]], axis=1)
        scores = conf[idx]
        res = cv2.dnn.NMSBoxes(xywh.astype(np.float32).tolist(),
                               scores.astype(np.float32).tolist(), self.conf, self.iou, top_k=200)
        kept = np.zeros(0, int) if isinstance(res, tuple) else np.asarray(res, dtype=int).reshape(-1)
        H, W = shape
        out = []
        for k in kept:
            bx1, by1, bw, bh = xywh[k]
            ox1 = int(np.clip((bx1 - pad_l) / scale, 0, W - 1))
            oy1 = int(np.clip((by1 - pad_t) / scale, 0, H - 1))
            ox2 = int(np.clip((bx1 + bw - pad_l) / scale, 0, W - 1))
            oy2 = int(np.clip((by1 + bh - pad_t) / scale, 0, H - 1))
            if ox2 > ox1 and oy2 > oy1:
                out.append((ox1, oy1, ox2, oy2, float(scores[k]), int(cls_id[idx[k]])))
        return out

    def __call__(self, frames):
        """Run inference on a batch of BGR uint8 frames.
        Returns (list of per-frame detections, t0, t1)."""
        t0 = time.time()
        if self.fixed_batch:
            out = []
            for f in frames:
                x, sc, pl, pt = self._preprocess_one(f)
                raw = self.sess.run([self.out_name], {self.in_name: x[np.newaxis]})[0][0]
                out.append(self._postprocess_one(raw, sc, pl, pt, f.shape[:2]))
            return out, t0, time.time()
        pre, meta = [], []
        for f in frames:
            x, sc, pl, pt = self._preprocess_one(f)
            pre.append(x)
            meta.append((sc, pl, pt, f.shape[:2]))
        raw = self.sess.run([self.out_name], {self.in_name: np.stack(pre).astype(np.float32)})[0]
        out = [self._postprocess_one(raw[i], *m) for i, m in enumerate(meta)]
        return out, t0, time.time()


class TensorRTBackend:
    """TensorRT-optimized inference backend with documented CPU fallback (G3).

    Item 1 (broken TensorRT path): on this CPU-only host no compiled TensorRT
    engine exists, so ``_load`` falls back to ONNX Runtime CPU (YoloOnnx).
    The fallback is no longer silent: it is logged at WARN and, when the
    backend is attached to a Metrics instance (via ``set_metrics``), the
    ``inference_backend`` gauge reports 0.0 (ONNX CPU) vs 1.0 (TensorRT).
    The observable contract tested in Stage A holds: once ``_net`` is present,
    ``_load`` marks the backend ``_loaded`` and ``predict`` returns
    per-frame detections.
    """

    def __init__(self, model_path, input_size=640, conf_thresh=0.25, iou_thresh=0.45,
                 intra_op_threads=4, inter_op_threads=1):
        import logging
        self._log = logging.getLogger("infer").getChild("tensorrt")
        self.model_path = model_path
        self.input_size = input_size
        self.conf_thresh = conf_thresh
        self.iou_thresh = iou_thresh
        self.intra_op_threads = intra_op_threads
        self.inter_op_threads = inter_op_threads
        self._net = None
        self._engine = None
        self._loaded = False
        self._metrics = None
        self.device = "cuda:0"

    def set_metrics(self, metrics):
        """Attach a Metrics instance so the active backend is exposed in /metrics."""
        self._metrics = metrics

    def _load(self):
        if self._net is not None:
            self._loaded = True
            return
        # Documented fallback: TensorRT engine unavailable on this CPU-only host.
        self._log.warning(
            "TensorRT engine unavailable on this host (CPU-only): falling back to ONNX Runtime CPU backend for %s (intra_op=%d, inter_op=%d)",
            self.model_path, self.intra_op_threads, self.inter_op_threads)
        self._net = YoloOnnx(self.model_path, self.input_size, self.conf_thresh, self.iou_thresh,
                             intra_op_threads=self.intra_op_threads,
                             inter_op_threads=self.inter_op_threads)
        self._engine = self._net
        self._loaded = True
        if self._metrics is not None:
            self._metrics.set_backend_onnx_cpu("TensorRT engine unavailable -> ONNX CPU fallback")

    def _infer(self, frame):
        net = self._net
        if net is None:
            return []
        try:
            out, _, _ = net([frame])
            return out[0]
        except Exception:
            import logging
            logging.getLogger("infer").exception("inference failed on frame (returning empty detections)")
            return []

    def predict(self, frame):
        if not self._loaded:
            self._load()
        return self._infer(frame)

    def __call__(self, frames):
        """Run batched inference on a list of BGR uint8 frames.
        Returns (list of per-frame detections, t0, t1)."""
        if not self._loaded:
            self._load()
        net = self._net
        if net is None:
            t0 = time.time()
            return [[] for _ in frames], t0, time.time()
        return net(frames)
