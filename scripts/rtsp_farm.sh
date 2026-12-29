#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# RTSP source farm: start/stop N looping H.264 720p30 streams on mediamtx.
#   scripts/rtsp_farm.sh --up     start mediamtx + ffmpeg loop publishers
#   scripts/rtsp_farm.sh --down   stop everything
#   scripts/rtsp_farm.sh --status list PIDs + quick probe
#   scripts/rtsp_farm.sh --probe  ffprobe each stream over RTSP/TCP
# Streams: rtsp://127.0.0.1:8554/cam_01..cam_08 + cam_10
# ---------------------------------------------------------------------------
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLIPS="$ROOT/media/clips"
CFG="$ROOT/config/mediamtx.rtsp-farm.yml"
MED="$ROOT/bin/mediamtx"
PIDS="$ROOT/logs/pids"
HOST=127.0.0.1; PORT=8554
declare -A CAMS=([cam_01]=1 [cam_02]=1 [cam_03]=1 [cam_04]=1 [cam_05]=1 [cam_06]=1 [cam_07]=1 [cam_08]=1 [cam_09]=1 [cam_10]=1 [cam_11]=1 [cam_12]=1 [cam_13]=1 [cam_14]=1 [cam_15]=1 [cam_16]=1)
ORDER=(cam_01 cam_02 cam_03 cam_04 cam_05 cam_06 cam_07 cam_08 cam_09 cam_10 cam_11 cam_12 cam_13 cam_14 cam_15 cam_16)
mkdir -p "$ROOT/logs" "$ROOT/media/clips"

port_open() { (exec 3<>"/dev/tcp/$HOST/$PORT") 2>/dev/null && exec 3>&- ; }  # returns true if open
wait_port() { for i in $(seq 1 40); do port_open && return 0; sleep 0.5; done; return 1; }
mediamtx_pid() { pgrep -f "mediamtx $CFG" | head -1; }

up() {
  echo '== clip check =='
  local missing=0
  for cam in "${ORDER[@]}"; do
    if [ ! -s "$CLIPS/$cam.mp4" ]; then echo "  MISSING $cam.mp4"; missing=1; fi
  done
  [ $missing -eq 1 ] && { echo 'clips missing; run: bash scripts/gen_clips.sh'; exit 1; }
  echo '== start mediamtx =='
  if [ -n "$(mediamtx_pid)" ]; then echo '  mediamtx already running pid '$(mediamtx_pid); else
    "$MED" "$CFG" >"$ROOT/logs/mediamtx.stdout.log" 2>&1 &
    echo "  mediamtx pid $!"
  fi
  if wait_port; then
    echo '  rtsp listening on :8554'
  else
    echo '  ERROR: rtsp port not open'
    tail -n 30 "$ROOT/logs/mediamtx.stdout.log" 2>/dev/null || true
    exit 1
  fi
  echo '== start ffmpeg loop publishers =='
  : > "$PIDS"
  for cam in "${ORDER[@]}"; do
    if pgrep -f "8554/$cam" >/dev/null; then echo "  $cam already up"; continue; fi
    ffmpeg -hide_banner -loglevel error -re -stream_loop -1 -i "$CLIPS/$cam.mp4" \
      -c copy -f rtsp -rtsp_transport tcp "rtsp://$HOST:$PORT/$cam" \
      >"$ROOT/logs/ff_$cam.log" 2>&1 &
    echo "$cam $!" >> "$PIDS"
    echo "  $cam pid $!"
  done
  sleep 3
  echo '== probe =='
  probe
  echo '== farm UP: '${#ORDER[@]}' streams =='
}

down() {
  echo '== stop ffmpeg publishers =='
  local c p
  while read -r c p; do kill "$p" 2>/dev/null && echo "  kill $c (pid $p)" || echo "  $c not running"; done < "$PIDS"
  pkill -f "8554/cam_" 2>/dev/null
  echo '== stop mediamtx =='
  local mp; mp=$(mediamtx_pid); [ -n "$mp" ] && kill "$mp" 2>/dev/null && echo "  kill mediamtx pid $mp"
  rm -f "$PIDS"
  echo '== farm DOWN =='
}

probe() {
  local cam
  echo 'stream | codec | WxH | fps'
  for cam in "${ORDER[@]}"; do
    readr=$(ffprobe -v error -rw_timeout 8000000 -protocol_whitelist "rtsp,rtp,file,pipe,udp,tcp" \
      -i "rtsp://$HOST:$PORT/$cam" \
      -show_entries stream=codec_name,width,height,avg_frame_rate \
      -select_streams v:0 -of csv=p=0 2>/dev/null | head -1)
    if [ -n "$readr" ]; then echo "$cam | $readr"
    else echo "$cam | (not ready)"; fi
  done
}

status() {
  echo "mediamtx pid: $(mediamtx_pid)"; echo "-- publishers --"; cat "$PIDS" 2>/dev/null || echo '(none)'
  probe
}

case "${1:---up}" in
  --up) up ;;
  --down) down ;;
  --probe) probe ;;
  --status|status) status ;;
  *) echo "usage: $0 --up|--down|--probe|--status"; exit 2;;
esac
