# Copy every job the app stored on the phone (including rejected retake frames that never upload
# their extraction) into .\pulled\jobs, ready for: python eval/import_captures.py --jobs pulled/jobs
# The app keeps jobs in its external files dir, so no root is needed.
$dest = "pulled"
New-Item -ItemType Directory -Force $dest | Out-Null
adb pull /sdcard/Android/data/com.fieldcapture/files/jobs $dest
Write-Host "pulled to $dest\jobs"
