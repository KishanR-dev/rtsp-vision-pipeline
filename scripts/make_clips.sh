#!/usr/bin/env bash
# Prepare loopable H.264 clips for the RTSP farm from media/raw/*.webm.
# Each output: fixed resolution/fps, closed GOP, camera-name burn-in so any
# consumer can visually confirm which stream it is reading.
#   usage: make_clips.sh [WIDTH] [FPS]
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RAW="$ROOT/media/raw"
CLIPS="$ROOT/media/clips"
WIDTH="${1:-1280}"   # target width (height derived, even)
FPS="${2:-30}"
HEIGHT=$(( WIDTH * 9 / 16 / 2 * 2 ))
mkdir -p "$CLIPS"

for f in "$RAW"/*.webm "$RAW"/*.mp4 "$RAW"/*.ogv; do
  [ -e "$f" ] || continue
  name=$(basename "$f"); cam="${name%.*}"
  out="$CLIPS/$cam.mp4"
  h264=$(ffprobe -v error -select_streams v:0 -show_entries stream=codec_name -of csv=p=0 "$f" 2>/dev/null)
  # burn camera label top-left
  if ! ffmpeg -hide_banner -loglevel error -i "$f" \
      -vf "scale=${WIDTH}:${HEIGHT}:force_original_aspect_ratio=decrease,pad=${WIDTH}:${HEIGHT}:(ow-iw)/2:(oh-ih)/2,fps=${FPS},drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf:text='${cam}':x=24:y=24:fontsize=42:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=10" \
      -c:v libx264 -preset veryfast -tune fastdecode -profile:v baseline -level 4.1 \
      -g "$((FPS*2))" -keyint_min "$FPS" -sc_threshold 0 -pix_fmt yuv420p \
      -an -movflags +faststart -t 20 -y "$out"; then
    echo "FAIL $cam"
  else
    dur=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$out")
    echo "OK   $cam ${WIDTH}x${HEIGHT}@${FPS} len=${dur}s"
  fi
done
