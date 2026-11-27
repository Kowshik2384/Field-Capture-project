"""Stretch goal: cost per job and capture-to-record latency, and the effect of cutting cost.

Runs the SAME labeled test frames through extraction under two configurations and reports
tokens, cost, model latency and accuracy side by side, so a cost cut is never bought with
accuracy we didn't measure:

  baseline   : image long side 1280 px, full frame
  optimized  : image long side 768 px, nameplates cropped to the on-device OCR text area

    python eval/cost_latency.py                     # test split, cached where possible
    python eval/cost_latency.py --cache-mode replay # numbers from cache only
    python eval/cost_latency.py --records samples   # also summarise latency from real job records

Per-job cost = measured mean cost per capture type x the capture mix of the real sample jobs
(if --records is given), else a stated assumed mix.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
from collections import defaultdict
from pathlib import Path

from common import LABELS, RESULTS, ROOT, frame_path, load_labels, write_json
from run_eval import _MISSING, FIELDS, score_field

from app import quality as Q
from app.config import load_settings
from app.pipeline import run_extraction
from app.providers import build_provider, resolve_replay_settings

CONFIGS = {
    "baseline": {"max_image_side": 1280, "nameplate_roi_crop": False},
    "optimized": {"max_image_side": 768, "nameplate_roi_crop": True},
}
ASSUMED_MIX = {"nameplate": 2, "damage": 5, "note": 3}   # used only when no real records are given
BEGIN, END = "<!-- COST-LATENCY:BEGIN -->", "<!-- COST-LATENCY:END -->"


def pct(vals, q):
    s = sorted(vals)
    return s[min(len(s) - 1, int(q * (len(s) - 1) + 0.5))] if s else None


def run_config(name, overrides, rows, cache_mode, thresholds, today):
    settings = resolve_replay_settings(load_settings(**overrides, **({"cache_mode": cache_mode} if cache_mode else {})))
    provider = build_provider(settings)
    per_type = defaultdict(lambda: {"n": 0, "cost": [], "in_tok": [], "out_tok": [], "lat": [], "errors": 0})
    correct = defaultdict(list)
    for r in rows:
        kind = r["kind"]
        meta = dict(r.get("meta") or {})
        meta.setdefault("type", kind)
        image = frame_path(r).read_bytes() if r.get("file") else None
        if kind == "note":
            meta.setdefault("note_text", r.get("note_text", ""))
        if image and "image" not in meta:
            m = Q.compute_metrics(frame_path(r), thresholds["downscale_long_side"])
            meta["image"] = {"width": m.width, "height": m.height}
        ex = run_extraction(provider, settings, meta, image, today=today, thresholds=thresholds)
        t = per_type[kind]
        t["n"] += 1
        if ex.get("error"):
            t["errors"] += 1
        calls = ex.get("calls") or []
        t["cost"].append(sum(c["cost_usd"] for c in calls))
        t["in_tok"].append(sum(c["input_tokens"] for c in calls))
        t["out_tok"].append(sum(c["output_tokens"] for c in calls))
        t["lat"].append(sum(c["latency_ms"] for c in calls if not c.get("cached")) or None)
        for f in FIELDS[kind]:
            truth = r["truth"].get(f, _MISSING)
            ok = score_field(kind, f, ((ex.get("fields") or {}).get(f) or {}).get("value"), truth)
            if ok is not None:
                correct[f"{kind}.{f}"].append(ok)
    out = {"config": overrides, "by_type": {}, "accuracy": {}}
    for kind, t in per_type.items():
        lat = [x for x in t["lat"] if x]
        out["by_type"][kind] = {
            "n": t["n"], "errors": t["errors"],
            "mean_cost_usd": round(statistics.mean(t["cost"]), 6) if t["cost"] else 0,
            "mean_input_tokens": round(statistics.mean(t["in_tok"])) if t["in_tok"] else 0,
            "mean_output_tokens": round(statistics.mean(t["out_tok"])) if t["out_tok"] else 0,
            "median_latency_ms": round(statistics.median(lat)) if lat else None,
            "p90_latency_ms": round(pct(lat, 0.9)) if lat else None,
            "latency_note": None if lat else "all calls served from cache - latency not measured in this run",
        }
    for k, v in correct.items():
        out["accuracy"][k] = round(sum(v) / len(v), 3)
    return out


def job_mix_from_records(records_dir: Path) -> tuple[dict, list]:
    mix, lat = defaultdict(list), []
    for p in sorted(records_dir.glob("*.json")):
        rec = json.loads(p.read_text(encoding="utf-8"))
        counts = defaultdict(int)
        for c in rec.get("captures", []):
            if c.get("status") == "accepted":
                counts[c["type"]] += 1
        for k in ("nameplate", "damage", "note"):
            mix[k].append(counts[k])
        L = (rec.get("processing") or {}).get("latency") or {}
        lat.append({"job": rec.get("job_id"), **L, "cost_usd": (rec.get("processing") or {}).get("cost_usd")})
    return {k: statistics.mean(v) for k, v in mix.items()} if mix else {}, lat


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--labels", type=Path, default=LABELS)
    ap.add_argument("--split", default="test", choices=["test", "tune", "all"])
    ap.add_argument("--cache-mode", default=None)
    ap.add_argument("--records", type=Path, help="folder of real job_record JSON files (e.g. samples/)")
    ap.add_argument("--no-report", action="store_true")
    ap.add_argument("--out", type=Path, default=RESULTS)
    args = ap.parse_args()

    thresholds = Q.load_thresholds()
    rows = [r for r in load_labels(args.labels)
            if (args.split == "all" or r.get("split") == args.split)
            and r.get("kind") in FIELDS and r.get("truth")
            and not any(v == "TODO" for v in r["truth"].values())]
    if not rows:
        raise SystemExit("no labeled rows with truth for this split")
    today = dt.date.fromisoformat(rows[0].get("eval_today", dt.date.today().isoformat()))
    results = {name: run_config(name, ov, rows, args.cache_mode, thresholds, today) for name, ov in CONFIGS.items()}

    mix, record_latency = (job_mix_from_records(args.records) if args.records else ({}, []))
    mix_src = f"mean of {len(record_latency)} real job records" if mix else f"assumed mix {ASSUMED_MIX}"
    mix = mix or ASSUMED_MIX
    for name, res in results.items():
        res["per_job_cost_usd"] = round(sum(mix.get(k, 0) * v["mean_cost_usd"] for k, v in res["by_type"].items()), 5)
    summary = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"), "n_rows": len(rows),
               "job_mix": mix, "job_mix_source": mix_src, "configs": results, "record_latency": record_latency}
    write_json(args.out / "cost_latency.json", summary)
    md = render(summary)
    print(md)
    if not args.no_report:
        rep = ROOT / "docs" / "EVAL_REPORT.md"
        text = rep.read_text(encoding="utf-8")
        if BEGIN not in text:
            text += f"\n## Cost and latency\n\n{BEGIN}\n{END}\n"
        head, rest = text.split(BEGIN, 1)
        _, tail = rest.split(END, 1)
        rep.write_text(f"{head}{BEGIN}\n{md}\n{END}{tail}", encoding="utf-8")


def render(s):
    L = [f"_Generated {s['generated_at']} on {s['n_rows']} labeled frames. Job mix: {s['job_mix_source']}._", "",
         "| Config | Type | n | Input tok | Output tok | Cost/capture | Median latency | p90 latency |",
         "|---|---|---|---|---|---|---|---|"]
    for name, res in s["configs"].items():
        for kind, v in res["by_type"].items():
            L.append(f"| {name} | {kind} | {v['n']} | {v['mean_input_tokens']} | {v['mean_output_tokens']} | "
                     f"${v['mean_cost_usd']:.5f} | {v['median_latency_ms'] or '-'} ms | {v['p90_latency_ms'] or '-'} ms |")
    L += ["", "| Config | Cost per job | " + " | ".join(sorted(next(iter(s['configs'].values()))['accuracy'])) + " |",
          "|---|---|" + "---|" * len(next(iter(s['configs'].values()))['accuracy'])]
    for name, res in s["configs"].items():
        L.append(f"| {name} | ${res['per_job_cost_usd']:.4f} | " +
                 " | ".join(f"{res['accuracy'][k]:.0%}" for k in sorted(res["accuracy"])) + " |")
    if s["record_latency"]:
        L += ["", "Capture-to-record latency from real walk-throughs:", "",
              "| Job | median capture->extracted | max | job end -> record | cost |", "|---|---|---|---|---|"]
        for r in s["record_latency"]:
            L.append(f"| `{r['job']}` | {r.get('capture_to_extracted_s_median')} s | {r.get('capture_to_extracted_s_max')} s | "
                     f"{r.get('job_end_to_record_s')} s | ${r.get('cost_usd')} |")
    return "\n".join(L)


if __name__ == "__main__":
    main()
