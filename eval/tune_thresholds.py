"""Pick quality-gate thresholds from labeled frames in the TUNE split.

For each check we sweep the threshold over the tune split and measure:
  recall = share of frames labeled with that defect that the check catches
  FRR    = share of usable frames the check wrongly rejects (what makes a tech switch it off)
The gate rejects a frame if ANY check fires, so the false-reject budget (--max-frr, default 5%)
is split across the checks (union bound), each check takes the highest-recall threshold within
its share, and the COMBINED FRR of the whole gate (all checks, incl. OCR framing) is then
measured and reported.

    python eval/tune_thresholds.py [--max-frr 0.05] [--dry-run] [--out DIR]

Writes <out>/threshold_sweep.json and (unless --dry-run) shared/config/quality_thresholds.json
with per-key provenance. A check that could not be tuned keeps its old value and is listed as
untuned, and the file stays marked provisional.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import numpy as np
from common import LABELS, RESULTS, ROOT, frame_path, load_labels, write_json

from app import quality as Q

# check -> (metric, direction, thresholds key): "below" = reject when metric < t, "above" = metric > t
CHECKS = {
    "dark": ("mean_luma", "below", "dark_mean_luma_min"),
    "blur": ("lap_tile_p90", "below", "blur_tile_p90_min"),
    "featureless": ("contrast_std", "below", "featureless_contrast_min"),
    "glare": ("bright_frac", "above", "glare_bright_frac_max"),
}
ALT_BLUR = "lap_var"   # reported for comparison: global Laplacian variance


def sweep(values_bad, values_good, direction, candidates):
    out = []
    vb, vg = np.asarray(values_bad, float), np.asarray(values_good, float)
    for t in candidates:
        rej_b = (vb < t) if direction == "below" else (vb > t)
        rej_g = (vg < t) if direction == "below" else (vg > t)
        out.append({"t": float(t), "recall": float(rej_b.mean()) if len(vb) else float("nan"),
                    "frr": float(rej_g.mean()) if len(vg) else float("nan")})
    return out


def candidates(values):
    v = sorted(set(values))
    mids = [(a + b) / 2 for a, b in zip(v, v[1:])]
    # end points so "reject nothing" and "reject all observed" are always available
    return [v[0] - 1e-6] + mids + [v[-1] + 1e-6] if v else []


def pick(rows, max_frr, direction):
    ok = [r for r in rows if not np.isnan(r["frr"]) and r["frr"] <= max_frr and not np.isnan(r["recall"])]
    if not ok:
        return None
    best_rec = max(r["recall"] for r in ok)
    tied = [r for r in ok if r["recall"] == best_rec]
    # among equal recall prefer the most lenient threshold (fewest false rejects, widest margin)
    return min(tied, key=lambda r: (r["frr"], r["t"] if direction == "below" else -r["t"]))


def combined_gate(rows, metrics, thresholds):
    good = bad = fr = caught = 0
    for r in rows:
        m = Q.QualityMetrics(**metrics[r["id"]])
        ocr = None
        meta = r.get("meta") or {}
        if r.get("kind") == "nameplate" and (meta.get("ocr") or {}).get("blocks") is not None:
            ocr = Q.OcrSummary.from_blocks(meta["ocr"]["blocks"], m.width, m.height, thresholds["nameplate_edge_margin_frac"])
        rejected = not Q.judge(m, thresholds, r.get("kind", "other"), ocr).passed
        if r.get("usable"):
            good += 1
            fr += rejected
        else:
            bad += 1
            caught += rejected
    return {"n_good": good, "n_bad": bad,
            "combined_frr": round(fr / good, 3) if good else None,
            "combined_recall": round(caught / bad, 3) if bad else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-frr", type=float, default=0.05, help="budget for the WHOLE gate")
    ap.add_argument("--dry-run", action="store_true", help="print only; write nothing")
    ap.add_argument("--labels", type=Path, default=LABELS)
    ap.add_argument("--out", type=Path, default=RESULTS)
    args = ap.parse_args()

    thresholds = Q.load_thresholds()
    rows = [r for r in load_labels(args.labels) if r.get("split") == "tune" and r.get("usable") is not None and r.get("file")]
    if not rows:
        raise SystemExit("no labeled rows with split=tune")
    metrics = {r["id"]: Q.compute_metrics(frame_path(r), thresholds["downscale_long_side"]).to_dict() for r in rows}

    per_check = args.max_frr / len(CHECKS)
    report = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"), "n_tune": len(rows),
              "max_frr_total": args.max_frr, "max_frr_per_check": per_check, "checks": {}}
    new = dict(thresholds)
    provenance = {k: v for k, v in (thresholds.get("provenance") or {}).items() if k in {c[2] for c in CHECKS.values()}}
    untuned = []
    for check, (metric, direction, key) in CHECKS.items():
        bad = [metrics[r["id"]][metric] for r in rows if check in (r.get("unusable_reasons") or [])]
        good = [metrics[r["id"]][metric] for r in rows if r.get("usable")]
        if not bad or not good:
            report["checks"][check] = {"skipped": f"need both defect and usable frames (bad={len(bad)}, good={len(good)})"}
            untuned.append(key)
            continue
        table = sweep(bad, good, direction, candidates(bad + good))
        best = pick(table, per_check, direction)
        entry = {"metric": metric, "direction": direction, "n_bad": len(bad), "n_good": len(good),
                 "previous": thresholds.get(key), "chosen": best, "bad_values": sorted(bad),
                 "good_values_range": [min(good), max(good)], "sweep": table}
        if check == "blur":
            alt_bad = [metrics[r["id"]][ALT_BLUR] for r in rows if "blur" in (r.get("unusable_reasons") or [])]
            alt_good = [metrics[r["id"]][ALT_BLUR] for r in rows if r.get("usable")]
            entry["alternative_global_lap_var"] = pick(sweep(alt_bad, alt_good, "below", candidates(alt_bad + alt_good)), per_check, "below")
        if best and best["recall"] == 0:
            best = None   # nothing separable within the FRR share: a threshold that catches nothing isn't "tuned"
            entry["chosen"] = None
        report["checks"][check] = entry
        if best:
            new[key] = round(best["t"], 4 if check == "glare" else 2)
            provenance[key] = {"tuned_on": f"{args.labels.name} split=tune", "n_bad": len(bad), "n_good": len(good),
                               "recall": round(best["recall"], 3), "frr": round(best["frr"], 3),
                               "date": dt.date.today().isoformat()}
        else:
            untuned.append(key)
    report["combined_on_tune"] = {"before": combined_gate(rows, metrics, thresholds),
                                  "after": combined_gate(rows, metrics, new)}

    print(f"tune frames: {len(rows)}  (FRR budget {args.max_frr:.0%} total, {per_check:.1%} per check)")
    for check, e in report["checks"].items():
        if "skipped" in e:
            print(f"  {check:11s}: skipped - {e['skipped']}")
            continue
        b = e["chosen"]
        if not b:
            print(f"  {check:11s}: no threshold catches defects within the FRR share - kept {e['previous']}")
            continue
        print(f"  {check:11s}: {e['metric']} {e['direction']} {b['t']:.3f}  recall {b['recall']:.0%}  FRR {b['frr']:.0%}"
              f"  (bad n={e['n_bad']}, good n={e['n_good']}, was {e['previous']})")
        alt = e.get("alternative_global_lap_var")
        if alt:
            print(f"               vs global lap_var: recall {alt['recall']:.0%} FRR {alt['frr']:.0%}")
    a = report["combined_on_tune"]["after"]
    over_budget = a["combined_frr"] is not None and a["combined_frr"] > args.max_frr
    print(f"  whole gate on tune split: FRR {a['combined_frr']}  recall {a['combined_recall']}")
    if over_budget:
        print(f"  WARNING: whole-gate FRR {a['combined_frr']:.0%} exceeds the {args.max_frr:.0%} budget "
              f"(untuned checks such as OCR framing also reject). File stays provisional.")
    if per_check * max(1, a["n_good"] or 0) < 1:
        print(f"  note: with {a['n_good']} usable frames, one false reject ({1 / max(1, a['n_good']):.1%}) "
              f"exceeds the per-check share {per_check:.1%}; label more usable frames for finer thresholds")
    if untuned:
        print(f"  NOT tuned (kept previous values): {', '.join(untuned)}")
    if args.dry_run:
        return
    write_json(args.out / "threshold_sweep.json", report)
    new["version"] = "tuned-" + dt.date.today().isoformat()
    new["provisional"] = bool(untuned) or over_budget
    new["provenance"] = dict(provenance, untuned=untuned, over_frr_budget=over_budget,
                             report=str((args.out / "threshold_sweep.json").as_posix()),
                             combined_on_tune=report["combined_on_tune"]["after"])
    (ROOT / "shared" / "config" / "quality_thresholds.json").write_text(json.dumps(new, indent=2) + "\n", encoding="utf-8")
    print("wrote shared/config/quality_thresholds.json (rebuild the Android app to pick it up)")


if __name__ == "__main__":
    main()
