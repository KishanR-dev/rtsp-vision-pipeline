FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860 \
    RTSP_STREAMS=cam_01,cam_02

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    fonts-dejavu-core \
    curl \
    ca-certificates \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install CPU-only PyTorch first so ultralytics export doesn't pull multi-GB CUDA wheels
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu && \
    pip install --no-cache-dir -r requirements.txt

# Install MediaMTX (RTSP server for the local container farm)
ARG MEDIAMTX_VERSION=v1.23.0
RUN mkdir -p bin logs outputs media/clips && \
    curl -fsSL "https://github.com/bluenviron/mediamtx/releases/download/${MEDIAMTX_VERSION}/mediamtx_${MEDIAMTX_VERSION}_linux_amd64.tar.gz" \
      | tar -xz -C bin mediamtx && \
    chmod +x bin/mediamtx

COPY . .
RUN chmod +x scripts/docker_entrypoint.sh scripts/gen_clips.sh scripts/rtsp_farm.sh

# Export YOLOv8n ONNX at build time and clean up intermediate weights
RUN python scripts/export_model.py && rm -f yolov8n.pt yolov8n.onnx

# Pre-generate synthetic cam_01, cam_02 clips so container startup is fast
RUN for cam in cam_01 cam_02; do \
      ffmpeg -hide_banner -loglevel error -f lavfi \
        -i "testsrc2=size=1280x720:rate=30:duration=20" \
        -vf "drawbox=x='mod(t*120,1280)':y=240:w=120:h=240:color=red@0.45:t=fill,drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf:text='${cam}':x=28:y=28:fontsize=46:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=10" \
        -c:v libx264 -preset veryfast -tune fastdecode -profile:v baseline -level 4.1 \
        -g 60 -keyint_min 30 -sc_threshold 0 -pix_fmt yuv420p -an -movflags +faststart -t 20 \
        "media/clips/${cam}.mp4"; \
    done && \
    chmod -R a+rwX /app/logs /app/outputs /app/media

EXPOSE 7860
CMD ["bash", "scripts/docker_entrypoint.sh"]
