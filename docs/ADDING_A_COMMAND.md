# Adding a voice command (e.g. "capture moisture reading [value] [location]")

Four touch points. Each is one entry, not a refactor.

1. **Parse it**: [Commands.kt](../android/app/src/main/java/com/fieldcapture/voice/Commands.kt)
   - add `data class CaptureMoisture(val value: Double?, val unit: String?, val location: String) : Command`
   - add a `CommandSpec("capture_moisture", "^$CAPTURE moisture(?: reading)? (\\d+(?:\\.\\d+)?)\\s*(percent|%|wme)?\\s*(.*)$") { m, vocab -> ... }`. Number words ("eighteen") need a small word→number map, because ASR often spells them out.
   - test in `CommandParserTest`
2. **Handle it**: `JobController.handle()`
   - a reading is data, not a photo: save like a note (`type = "moisture"`, `noteText` = transcript, value + location in `command.slots`). Optionally take a photo of the meter display through `captureImage("moisture", ...)`.
3. **Extract it**: `backend/app/extractors/moisture.py` + one line in `extractors/__init__.py`
   - slots straight from voice (value, unit, location; confidence from slot match), plus an optional photo read of the meter display, cross-checked against the spoken value.
4. **Use it**: `line_items.py`
   - e.g. a reading above the dry standard for the material → `ANTIMICROB-SF` / drying equipment. Replaces the 3-day default with "until readings reach dry standard".
   - add the type to the schema's capture `type` docs. The record builder already handles unknown types generically.

Then add ~5 spoken examples to `eval/labels.jsonl` (kind `note`-style rows) and re-run `run_eval.py`.
