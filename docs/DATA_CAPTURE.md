# Data capture protocol (do this early: thresholds and eval depend on it)

Rules from the brief: **own captures only, no people, only places you have permission to film.**

## Two passes

**Pass 1: tuning frames, gate in `measure_only`** (chaos panel → gate: measure_only). The app records metrics but never asks for a retake, so you collect bad frames on purpose.

**Pass 2: the 3 real walk-throughs, gate `enforce`.** These produce the demo, the sample job records, and the rejected retake frames.

All frames go through the app (mock glasses fed by the phone camera, or an H.265 video). That way the eval measures the real pipeline.

## Shot list (target ≥ 60 frames; brief minimum is 40, ≥10 nameplates, ≥10 low light)

| Group | How many | What | Ground truth to write down |
|---|---|---|---|
| Nameplates, good light | 10–12 | water heater, fridge, washer, dryer, AC/furnace, microwave, dishwasher, geyser… each from 2 distances | make, model, serial, manufacture date **exactly as printed** (photograph the plate with the phone camera close-up for reference) |
| Nameplates, low light | 5–6 | same plates, room lights off / cupboard / torch at an angle | same |
| Damage-like surfaces | 10–12 | real stains, peeling paint, cracks, a damp patch; ceiling corner; floor by sink; cabinet base | room, surface, damage type, **tape-measured width × height in inches** |
| Size references | (in the above) | put an outlet cover / switch plate / sheet of letter paper on the same wall in ~half the damage shots | tape size of damage box |
| Low light, other | 5–6 | dark cupboard, under sink, attic/loft corner | usable? |
| Deliberately bad | 10+ | fast head turn (blur), lens partly covered, plate cut off by frame edge, too far, glare from a torch on a metal plate | which defect(s) |
| Notes | 10 | speak notes like "note: subfloor soft by the cabinet", "note: musty smell under the sink", "note: T&P valve dripping" | category, component, condition, location |

Write ground truth **while you're in front of the object**. Nobody can reconstruct a serial number later from a blurry frame, and that's the point.

## After capturing

```powershell
powershell -File tools\pull_captures.ps1                 # phone -> .\pulled\jobs
.venv\Scripts\python eval\import_captures.py --jobs pulled\jobs
# edit eval\labels.jsonl: fill every TODO, set usable true/false, unusable_reasons, lighting
.venv\Scripts\python eval\tune_thresholds.py             # tune split only
.venv\Scripts\python eval\run_eval.py                    # test split -> docs/EVAL_REPORT.md
```

`usable` = could an estimator use this frame for its purpose? For a nameplate that means you can read the serial from this frame alone. For damage it means the extent of the damage is visible.
