# Evaluation report

## Method

- **Test set:** frames captured through the app (mock glasses, fed by the phone camera) in our own home, labeled by hand in front of the object. Schema: [eval/README.md](../eval/README.md). Split by a hash of the frame id into **tune** (thresholds) and **test** (everything reported below), so the thresholds are never scored on the frames they were tuned on.
- **Scoring:** make = canonical brand match. Model/serial = exact after uppercasing and stripping non-alphanumerics, with character error rate (CER) also reported. Date = year match (and month when both have one). Size = within ±50% of the tape measure, with MAPE also reported. Note free-text fields (component, condition, location) = content-word overlap ≥ 50%, with location synonyms merged ("by"/"near") but different relations kept apart ("under" ≠ "next to"), and wrong whenever exactly one side is negated ("soft" vs "not soft"). Rejected retake frames count only toward the quality gate, never toward extraction accuracy, because production never extracts them. When the truth is "not legible" (`null`), the answer only counts as correct if the model abstains.
- **Confidence** is scored as a separator of right from wrong (AUROC) and for calibration (ECE, per-bin accuracy), for both the model's raw self-report and our adjusted score.
- **Reproduce:** `python eval/run_eval.py --cache-mode replay` re-computes every number below from cached model responses in `eval/cache/`, with no API key.

## Results

Status: **TBD.** The generated section below is filled by `eval/run_eval.py` from real labeled frames. Nothing here is typed by hand.

<!-- AUTO-GENERATED:BEGIN -->
_not generated yet: capture and label the test set first (docs/DATA_CAPTURE.md)_
<!-- AUTO-GENERATED:END -->

## Threshold choice

`eval/tune_thresholds.py` sweeps each check over the tune split and picks the threshold with the highest catch rate subject to ≤ 5% false rejects on usable frames. The sweep goes to `eval/results/threshold_sweep.json`. For blur it also reports the global-Laplacian-variance alternative. We use the per-tile 90th percentile because a plain wall is low-texture even when it's sharp, and a global variance would reject it.

_Table of chosen thresholds with recall / FRR: TBD from the sweep._

## Five worst failures and causes

_Filled from `worst_failures` in `eval/results/summary.json`, with human-verified causes in `eval/failure_notes.json`._
