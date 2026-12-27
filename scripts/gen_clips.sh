#!/usr/bin/env bash
# Build the RTSP farm's loopable H.264 clips.
# cam_01..cam_08: synthetic motion scenes (testsrc2 + hue + moving box + label)
#   -> reproducible, no external license required, CC0-equivalent (generated).
# cam_10: real Wikimedia CC BY 3.0 footage (Central Link Light Rail), transcoded.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLIPS="$ROOT/media/clips"
WIDTH=1280; HEIGHT=720; FPS=30
mkdir -p "$CLIPS"
FONT=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf
ENC=(-c:v libx264 -preset veryfast -tune fastdecode -profile:v baseline -level 4.1 \
     -g 60 -keyint_min 30 -sc_threshold 0 -pix_fmt yuv420p -an -movflags +faststart -t 20)

# hue per camera so streams are visually distinct (degrees)
declare -A HUE=( [cam_01]=0 [cam_02]=30 [cam_03]=60 [cam_04]=90 [cam_05]=120 [cam_06]=180 [cam_07]=240 [cam_08]=300 )
declare -A BOXC=( [cam_01]=red [cam_02]=blue [cam_03]=green [cam_04]=yellow [cam_05]=magenta [cam_06]=cyan [cam_07]=orange [cam_08]=purple )

for cam in cam_01 cam_02 cam_03 cam_04 cam_05 cam_06 cam_07 cam_08; do
  out="$CLIPS/$cam.mp4"
  # moving drawbox gives clear motion; hue differentiates; label proves identity
  ffmpeg -hide_banner -loglevel error -f lavfi \
    -i "testsrc2=size=${WIDTH}x${HEIGHT}:rate=${FPS}:duration=20" \
    -vf "hue=h=${HUE[$cam]},drawbox=x='mod(t*120,1280)':y=240:w=120:h=240:color=${BOXC[$cam]}@0.45:t=fill,drawtext=fontfile=${FONT}:text='${cam}':x=28:y=28:fontsize=46:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=10" \
    "${ENC[@]}" "$out" && echo "OK $cam" || echo "FAIL $cam"
done

# Real CC BY 3.0 clip -> h264 720p30, label + no loop issues
RAW="$ROOT/media/raw/cam10_train.webm"
out="$CLIPS/cam_10.mp4"
if [ -f "$RAW" ]; then
  ffmpeg -hide_banner -loglevel error -i "$RAW" \
    -vf "scale=${WIDTH}:${HEIGHT}:force_original_aspect_ratio=decrease,pad=${WIDTH}:${HEIGHT}:(ow-iw)/2:(oh-ih)/2,fps=${FPS},drawtext=fontfile=${FONT}:text='cam_10':x=28:y=28:fontsize=46:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=10" \
    "${ENC[@]}" "$out" && echo "OK cam_10 (real CC BY 3.0)" || echo "FAIL cam_10"
else
  echo "cam_10 SKIP (no raw)"
fi

echo '--- result ---'
for c in "$CLIPS"/*.mp4; do
  echo "$c: $(ffprobe -v error -select_streams v:0 -show_entries stream=codec_name,width,height,avg_frame_rate -of csv=p=0 "$c" 2>/dev/null)"
done
