#!/usr/bin/env bash
# Convert recorded videos to H.265 MP4 for Mock Device Kit (HEVC only; H.264 is rejected).
#   tools/transcode_h265.sh raw_videos/kitchen.mp4 ...
set -euo pipefail
command -v ffmpeg >/dev/null || { echo "ffmpeg not found"; exit 1; }
for in in "$@"; do
  out="${in%.*}.h265.mp4"
  # On macOS you can swap libx265 for hevc_videotoolbox (hardware encoder).
  ffmpeg -y -i "$in" -c:v libx265 -tag:v hvc1 -preset medium -crf 23 -an \
    -vf "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2" "$out"
  echo "wrote $out"
done
