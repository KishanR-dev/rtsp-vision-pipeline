# RTSP source farm (rtsp-vision-pipeline)

Looped H.264 720p/30 source farm: `bin/mediamtx` (native binary) publishes
RTSP paths on 127.0.0.1:8554; per-stream ffmpeg copy-mux loopers feed it.
All streams read over RTSP/TCP - consumers never see local files.

## Streams (all h264, 1280x720, 30 fps)
  rtsp://127.0.0.1:8554/cam_01..cam_08   synthetic motion scenes (testsrc2+hue+moving box+label)
  rtsp://127.0.0.1:8554/cam_09,cam_11..cam_16   synthetic scenes added for the 16-stream pipeline bench
  rtsp://127.0.0.1:8554/cam_10          REAL footage: 4-Cars of Central Link Light Rail, CC BY 3.0
-> 16 looped streams total; 9 of them are started by scripts/rtsp_farm.sh, the 7 extra
   (cam_09, cam_11..16) by separate copy-mux loopers recorded in logs/pids_extra.
   All use the identical pattern: ffmpeg -re -stream_loop -1 -c copy -f rtsp -rtsp_transport tcp.

## Start / stop
  start  : bash scripts/rtsp_farm.sh --up      (mediamtx + 9 loopers; auto-skips running streams)
  stop   : bash scripts/rtsp_farm.sh --down
  probe  : bash scripts/rtsp_farm.sh --probe
  status : bash scripts/rtsp_farm.sh --status
  The 7 extra loopers: relaunch with
    for cam in cam_09 cam_11 cam_12 cam_13 cam_14 cam_15 cam_16; do
      ffmpeg -re -stream_loop -1 -i media/clips/$cam.mp4 -c copy \
        -f rtsp -rtsp_transport tcp rtsp://127.0.0.1:8554/$cam &
    done

## Regenerate clips
  bash scripts/gen_clips.sh   # builds cam_01..cam_08 + cam_10 (needs media/raw/cam10_train.webm)

## CPU budget (i7-8750H, 12 threads)
  720p/30 kept because copy-mux loopers are cheap (~2.5-2.7% each, ~44% for 16) plus
  mediamtx ~15-19%. 1080p only if the farm loopers stayed under ~60% total.

## Known bug (open)
  scripts/rtsp_farm.sh probe uses -protocol_whitelist "rtsp,file,pipe,udp,tcp" which is
  missing the rtp protocol ffmpeg needs internally for RTSP, so its built-in probe prints
  "(not ready)" for every stream even when healthy. Manual check that works:
    ffprobe -v error -rw_timeout 8000000 -i rtsp://127.0.0.1:8554/cam_01 \
      -show_entries stream=codec_name,width,height,avg_frame_rate -select_streams v:0 -of csv=p=0

## Footage sources & licenses
docs/footage_licenses.md (synthetic = generated, no external license; cam_10 = CC BY 3.0).
