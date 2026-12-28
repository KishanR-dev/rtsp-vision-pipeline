#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PORT="${PORT:-7860}"
STREAMS="${RTSP_STREAMS:-cam_01,cam_02}"
FONT="/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

mkdir -p logs outputs media/clips

# Ensure any requested cam_XX synthetic clip exists
IFS=',' read -ra CAM_LIST <<< "$STREAMS"
for cam in "${CAM_LIST[@]}"; do
  cam="$(echo "$cam" | xargs)"
  [ -z "$cam" ] && continue
  clip="media/clips/${cam}.mp4"
  if [ ! -s "$clip" ]; then
    echo "[entrypoint] generating synthetic clip $clip"
    ffmpeg -hide_banner -loglevel error -f lavfi \
      -i "testsrc2=size=1280x720:rate=30:duration=20" \
      -vf "drawbox=x='mod(t*120,1280)':y=240:w=120:h=240:color=cyan@0.45:t=fill,drawtext=fontfile=${FONT}:text='${cam}':x=28:y=28:fontsize=46:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=10" \
      -c:v libx264 -preset veryfast -tune fastdecode -profile:v baseline -level 4.1 \
      -g 60 -keyint_min 30 -sc_threshold 0 -pix_fmt yuv420p -an -movflags +faststart -t 20 \
      "$clip"
  fi
done

echo "[entrypoint] starting mediamtx on :8554"
./bin/mediamtx ./config/mediamtx.rtsp-farm.yml > logs/mediamtx.stdout.log 2>&1 &
MTX_PID=$!

cleanup() {
  echo "[entrypoint] shutting down farm..."
  pkill -P $$ 2>/dev/null || true
  kill "$MTX_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

for _ in $(seq 1 40); do
  if (exec 3<>"/dev/tcp/127.0.0.1/8554") 2>/dev/null; then
    exec 3>&-
    break
  fi
  sleep 0.25
done

for cam in "${CAM_LIST[@]}"; do
  cam="$(echo "$cam" | xargs)"
  [ -z "$cam" ] && continue
  echo "[entrypoint] publishing rtsp://127.0.0.1:8554/${cam}"
  ffmpeg -hide_banner -loglevel error -re -stream_loop -1 -i "media/clips/${cam}.mp4" \
    -c copy -f rtsp -rtsp_transport tcp "rtsp://127.0.0.1:8554/${cam}" \
    > "logs/ff_${cam}.log" 2>&1 &
done

sleep 1
echo "[entrypoint] launching pipeline streams=${STREAMS} port=${PORT}"
exec python -m src.main --config config/streams.yaml --streams "${STREAMS}" --host 0.0.0.0 --port "${PORT}"
