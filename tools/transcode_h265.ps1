# Convert recorded walk-through videos to H.265 MP4 for Mock Device Kit.
# Mock Device Kit only accepts HEVC (H.264 is rejected when the stream starts) and Android does not
# transcode for you. Portrait 720x1280 matches VideoQuality.HIGH.
#
#   powershell -File tools/transcode_h265.ps1 raw_videos\kitchen.mp4 [more files...]
#   -> writes raw_videos\kitchen.h265.mp4, then push to the phone:
#   adb push raw_videos\kitchen.h265.mp4 /sdcard/Download/
param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Inputs)
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Error "ffmpeg not found. Install with: winget install Gyan.FFmpeg"; exit 1
}
foreach ($in in $Inputs) {
    $out = [System.IO.Path]::ChangeExtension($in, ".h265.mp4")
    ffmpeg -y -i $in -c:v libx265 -tag:v hvc1 -preset medium -crf 23 -an `
        -vf "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2" $out
    Write-Host "wrote $out"
}
