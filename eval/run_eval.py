"""Evaluate the quality gate and extraction on the labeled test set.

    python eval/run_eval.py                       # test split, uses cache, calls the model on misses
    python eval/run_eval.py --cache-mode replay   # no API key needed; every number from cached replies
    python eval/run_eval.py --split all

Writes eval/results/summary.json, eval/results/predictions.jsonl and the generated section of
docs/EVAL_REPORT.md (between the AUTO-GENERATED markers; the hand-written analysis is kept).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

from common import LABELS, RESULTS, ROOT, frame_path, load_labels, write_json

from app import quality as Q
from app import validators as V
from app.config import load_settings
from app.pipeline import run_extraction
from app.extractors.common import norm_conf
from app.providers import build_provider, resolve_replay_settings

CONFUSABLE = set("0O1IL5S8B2Z6G")
FRAMING_REASONS = ("no_text", "cut_off", "too_far", "featureless")
REPORT = ROOT / "docs" / "EVAL_REPORT.md"
BEGIN, END = "<!-- AUTO-GENERATED:BEGIN -->", "<!-- AUTO-GENERATED:END -->"


# ------------------------------------------------------------------ scoring

def cer(pred: str, truth: str) -> float:
    a, b = V.norm_code(pred), V.norm_code(truth)
    if not b:
        return 0.0 if not a else 1.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1] / len(b)


def score_field(kind: str, name: str, pred, truth) -> bool | None:
    """True/False, or None if the field is not scored for this row (no truth key)."""
    if truth is _MISSING:
        return None
    if truth is None:                       # nothing legible / not present: correct only if model abstains
        return pred in (None, "")
    if pred in (None, ""):
        return False
    if name == "make":
        return V.canonical_make(str(pred))[0].lower() == V.canonical_make(str(truth))[0].lower()
    if name in ("model", "serial"):
        return V.norm_code(str(pred)) == V.norm_code(str(truth))
    if name == "manufacture_date":
        py, pm = V.parse_date(str(pred))
        ty, tm = V.parse_date(str(truth))
        if ty is None:          # truth not in YYYY[-MM[-DD]] form: compare as written
            return str(pred).strip().lower() == str(truth).strip().lower()
        if py is None:
            return False
        return py == ty and (tm is None or pm is None or pm == tm)
    if name == "surface":
        cat = lambda s: "wall" if "wall" in str(s).lower() else str(s).lower()  # noqa: E731
        return cat(pred) == cat(truth)
    if name == "damage_type":
        allowed = truth if isinstance(truth, list) else [truth]
        return str(pred) in allowed
    if name == "size_sqft":
        try:
            t = float(truth)
            return t > 0 and abs(float(pred) - t) / t <= 0.5
        except (TypeError, ValueError):
            return False
    if kind == "note" and name in ("component", "condition", "location"):
        # free text: same meaning, different words ("near the cabinet" ~ "by the cabinet")
        return token_overlap(str(pred), str(truth)) >= 0.5
    return str(pred).strip().lower() == str(truth).strip().lower()


_STOP = {"the", "a", "an", "of", "to", "is", "are", "it", "its", "this", "that"}
# location words that mean the same thing are merged; different relations stay different
_SYN = {"by": "near", "near": "near", "next": "near", "beside": "near", "at": "near", "close": "near",
        "under": "under", "beneath": "under", "below": "under", "underneath": "under",
        "above": "over", "over": "over", "behind": "behind", "inside": "in", "in": "in", "on": "on"}
_NEG = {"no", "not", "never", "without", "none", "isnt", "doesnt", "dont", "arent", "wasnt"}


def _toks(s: str) -> list[str]:
    return [_SYN.get(w, w) for w in re.findall(r"[a-z0-9]+", s.lower().replace("'", "")) if w not in _STOP]


def token_overlap(a: str, b: str) -> float:
    """Jaccard over content words; 0 if exactly one side is negated ("soft" vs "not soft")."""
    ta, tb = _toks(a), _toks(b)
    if bool(set(ta) & _NEG) != bool(set(tb) & _NEG):
        return 0.0
    sa, sb = set(ta) - _NEG, set(tb) - _NEG
    if not sa and not sb:
        return 1.0
    return len(sa & sb) / len(sa | sb) if sa | sb else 0.0


def has_todo(v) -> bool:
    if isinstance(v, str):
        return v.strip().upper() == "TODO"
    if isinstance(v, list):
        return any(has_todo(x) for x in v)
    if isinstance(v, dict):
        return any(has_todo(x) for x in v.values())
    return False


class _Missing:
    pass


_MISSING = _Missing()

FIELDS = {"nameplate": ["make", "model", "serial", "manufacture_date"],
          "damage": ["room", "surface", "damage_type", "size_sqft"],
          "note": ["category", "component", "condition", "location"]}


def auc(pos: list[float], neg: list[float]) -> float | None:
    """AUROC that confidence separates correct (pos) from wrong (neg) answers."""
    if not pos or not neg:
        return None
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def calibration(pairs: list[tuple[float, bool]], bins=(0, .2, .4, .6, .8, 1.0001)):
    out, ece, n = [], 0.0, len(pairs)
    for lo, hi in zip(bins, bins[1:]):
        b = [(c, ok) for c, ok in pairs if lo <= c < hi]
        if not b:
            out.append({"bin": f"{lo:.1f}-{min(hi, 1):.1f}", "n": 0, "accuracy": None, "mean_conf": None})
            continue
        acc = sum(ok for _, ok in b) / len(b)
        mc = sum(c for c, _ in b) / len(b)
        ece += len(b) / n * abs(acc - mc)
        out.append({"bin": f"{lo:.1f}-{min(hi, 1):.1f}", "n": len(b), "accuracy": round(acc, 3), "mean_conf": round(mc, 3)})
    return out, round(ece, 3)


def likely_causes(row, metrics, pred, truth, thresholds, field, ex) -> list[str]:
    causes = []
    if ex and ex.get("error"):
        causes.append(f"extraction error: {str(ex['error'])[:80]}")
    if metrics:
        if metrics["mean_luma"] < thresholds["dark_mean_luma_min"] * 1.5:
            causes.append(f"low light (mean luma {metrics['mean_luma']:.0f})")
        if metrics["lap_tile_p90"] < thresholds["blur_tile_p90_min"] * 1.5:
            causes.append(f"soft/blurred (sharpness {metrics['lap_tile_p90']:.0f})")
        if metrics["bright_frac"] > thresholds["glare_bright_frac_max"] / 2:
            causes.append(f"glare ({metrics['bright_frac']:.1%} clipped)")
    if pred in (None, ""):
        causes.append("model abstained (returned null)")
    elif truth not in (None, _MISSING) and field in ("model", "serial"):
        p, t = V.norm_code(str(pred)), V.norm_code(str(truth))
        if len(p) == len(t):
            diffs = [(a, b) for a, b in zip(p, t) if a != b]
            if diffs and all(a in CONFUSABLE and b in CONFUSABLE for a, b in diffs):
                causes.append("look-alike character confusion " + ", ".join(f"{b}->{a}" for a, b in diffs))
        elif len(p) < len(t):
            causes.append(f"dropped {len(t) - len(p)} character(s) (cut off or merged)")
        else:
            causes.append(f"{len(p) - len(t)} extra character(s) (read adjacent text)")
    if field == "size_sqft" and ex:
        m = ((ex.get("extra") or {}).get("size") or {}).get("method")
        causes.append(f"size method: {m}")
    if (row.get("lighting") == "low") and not any("low light" in c for c in causes):
        causes.append("labeled low-light scene")
    return causes or ["no image-quality signal; model misread"]


# ------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test", choices=["test", "tune", "all"])
    ap.add_argument("--cache-mode", default=None, help="override FC_CACHE_MODE (readwrite|replay|off)")
    ap.add_argument("--no-report", action="store_true")
    ap.add_argument("--labels", type=Path, default=LABELS)
    ap.add_argument("--out", type=Path, default=RESULTS, help="results folder (default eval/results)")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    overrides = {"cache_mode": args.cache_mode} if args.cache_mode else {}
    settings = resolve_replay_settings(load_settings(**overrides))
    provider = build_provider(settings)
    thresholds = Q.load_thresholds()
    rows = [r for r in load_labels(args.labels) if args.split == "all" or r.get("split") == args.split]
    if not rows:
        raise SystemExit(f"no rows for split={args.split}")
    today = dt.date.fromisoformat(rows[0].get("eval_today", dt.date.today().isoformat()))

    preds_out, field_results = [], []   # field_results: dicts per scored field
    gate = {"tp": 0, "fp": 0, "fn": 0, "tn": 0, "by_reason": defaultdict(lambda: {"caught": 0, "n": 0})}
    costs, lats = [], []
    for r in rows:
        kind = r.get("kind")
        meta = dict(r.get("meta") or {})
        meta.setdefault("type", kind)
        metrics = None
        verdict = None
        if r.get("file"):
            try:
                metrics = Q.compute_metrics(frame_path(r), thresholds["downscale_long_side"]).to_dict()
            except Exception as e:  # noqa: BLE001 - unreadable frame: report it, keep going
                print(f"  skip {r['id']}: cannot read frame ({type(e).__name__}: {e})")
                preds_out.append({"id": r["id"], "kind": kind, "error": f"unreadable frame: {e}"})
                continue
            ocr = None
            if kind == "nameplate" and (meta.get("ocr") or {}).get("blocks") is not None:
                ocr = Q.OcrSummary.from_blocks(meta["ocr"]["blocks"], metrics["width"], metrics["height"],
                                               thresholds["nameplate_edge_margin_frac"])
            v = Q.judge(Q.QualityMetrics(**metrics), thresholds, kind, ocr)
            verdict = {"passed": v.passed, "reasons": v.reasons}
            if r.get("usable") is not None:
                bad = not r["usable"]
                rejected = not v.passed
                gate["tp" if bad and rejected else "fn" if bad else "fp" if rejected else "tn"] += 1
                for reason in r.get("unusable_reasons") or []:
                    gate["by_reason"][reason]["n"] += 1
                    # only the generic "framing" label is satisfied by any framing verdict
                    hit = reason in v.reasons or (reason == "framing" and any(x in v.reasons for x in FRAMING_REASONS))
                    gate["by_reason"][reason]["caught"] += int(hit)
            q = dict(meta.get("quality") or {})     # keep the phone's flagged_reasons if imported
            q["metrics"] = metrics
            q.setdefault("flagged_reasons", [])
            meta["quality"] = q
            meta.setdefault("image", {"width": metrics["width"], "height": metrics["height"]})

        truth = r.get("truth")
        if truth and has_todo(truth):
            print(f"  skip {r['id']}: truth still has TODO")
            truth = None
        if r.get("capture_status") == "rejected":
            truth = None   # production never extracts rejected frames; they only score the gate
        if truth is None or kind not in FIELDS:
            preds_out.append({"id": r["id"], "kind": kind, "metrics": metrics, "verdict": verdict})
            continue
        image = frame_path(r).read_bytes() if r.get("file") else None
        if kind == "note":
            meta.setdefault("note_text", r.get("note_text", ""))
        ex = run_extraction(provider, settings, meta, image, today=today, thresholds=thresholds)
        for c in ex.get("calls") or []:
            costs.append(c["cost_usd"])
            lats.append(c["latency_ms"])
        fields = ex.get("fields") or {}
        for name in FIELDS[kind]:
            t = truth.get(name, _MISSING)
            f = fields.get(name) or {}
            pred, conf, raw = f.get("value"), float(f.get("confidence") or 0), norm_conf(f.get("raw_confidence"))
            ok = score_field(kind, name, pred, t)
            if ok is None:
                continue
            fr = {"id": r["id"], "kind": kind, "field": name, "pred": pred, "truth": t, "correct": ok,
                  "confidence": conf, "raw_confidence": raw, "lighting": r.get("lighting", "normal"),
                  "source": r.get("source"), "error": ex.get("error")}
            if name in ("model", "serial") and t not in (None, _MISSING) and pred:
                fr["cer"] = round(cer(str(pred), str(t)), 3)
            if name == "size_sqft" and t not in (None, _MISSING) and pred is not None:
                try:
                    tv, pv = float(t), float(pred)
                except (TypeError, ValueError):
                    tv = pv = None
                    print(f"  {r['id']}: size truth/pred not numeric ({t!r}, {pred!r}) - write sq ft as a number")
                if tv and tv > 0:
                    fr["abs_pct_err"] = round(abs(pv - tv) / tv, 3)
                fr["size_method"] = ((ex.get("extra") or {}).get("size") or {}).get("method")
            if not ok:
                fr["causes"] = likely_causes(r, metrics, pred, t, thresholds, name, ex)
            field_results.append(fr)
        preds_out.append({"id": r["id"], "kind": kind, "metrics": metrics, "verdict": verdict,
                          "extraction": ex})

    # ---------------------------------------------------------- aggregate
    def acc(sel):
        return (round(sum(x["correct"] for x in sel) / len(sel), 3), len(sel)) if sel else (None, 0)

    per_field = {}
    for kind, names in FIELDS.items():
        for name in names:
            sel = [x for x in field_results if x["kind"] == kind and x["field"] == name]
            if not sel:
                continue
            a, n = acc(sel)
            a_norm, n_norm = acc([x for x in sel if x["lighting"] != "low"])
            a_low, n_low = acc([x for x in sel if x["lighting"] == "low"])
            entry = {"accuracy": a, "n": n, "normal_light": [a_norm, n_norm], "low_light": [a_low, n_low],
                     "abstain_rate": round(sum(x["pred"] in (None, "") for x in sel) / n, 3)}
            cers = [x["cer"] for x in sel if "cer" in x]
            if cers:
                entry["mean_cer"] = round(statistics.mean(cers), 3)
            errs = [x["abs_pct_err"] for x in sel if "abs_pct_err" in x]
            if errs:
                entry["size_mape"] = round(statistics.mean(errs), 3)
                entry["size_median_ape"] = round(statistics.median(errs), 3)
                by_m = defaultdict(list)
                for x in sel:
                    if "abs_pct_err" in x:
                        by_m[x.get("size_method")].append(x["abs_pct_err"])
                entry["size_mape_by_method"] = {k: [round(statistics.mean(v), 3), len(v)] for k, v in by_m.items()}
            per_field[f"{kind}.{name}"] = entry

    # Calibration is about answers the system gave: abstentions (null) are reported separately.
    # Raw and adjusted are compared on the SAME answers (those where the model reported a score).
    answered = [x for x in field_results if x["pred"] not in (None, "")]
    pairs = [(x["confidence"], x["correct"]) for x in answered]
    both = [x for x in answered if x["raw_confidence"] is not None]
    raw_pairs = [(x["raw_confidence"], x["correct"]) for x in both]
    adj_same = [(x["confidence"], x["correct"]) for x in both]
    cal, ece = calibration(pairs)
    raw_cal, raw_ece = calibration(raw_pairs) if raw_pairs else ([], None)
    conf_auc = auc([c for c, ok in pairs if ok], [c for c, ok in pairs if not ok])
    raw_auc = auc([c for c, ok in raw_pairs if ok], [c for c, ok in raw_pairs if not ok])
    adj_same_auc = auc([c for c, ok in adj_same if ok], [c for c, ok in adj_same if not ok])
    adj_same_cal, adj_same_ece = calibration(adj_same) if adj_same else ([], None)
    abstained = [x for x in field_results if x["pred"] in (None, "")]

    wrong = sorted([x for x in field_results if not x["correct"]], key=lambda x: -x["confidence"])
    worst = wrong[:5]
    notes_path = ROOT / "eval" / "failure_notes.json"
    human = json.loads(notes_path.read_text(encoding="utf-8")) if notes_path.exists() else {}
    for w in worst:
        key = f"{w['id']}.{w['field']}"
        if key in human:
            w["verified_cause"] = human[key]

    tp, fp, fn, tn = gate["tp"], gate["fp"], gate["fn"], gate["tn"]
    gate_summary = {
        "n": tp + fp + fn + tn, "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "recall_bad_frames": round(tp / (tp + fn), 3) if tp + fn else None,
        "false_reject_rate": round(fp / (fp + tn), 3) if fp + tn else None,
        "by_reason": {k: dict(v, recall=round(v["caught"] / v["n"], 3) if v["n"] else None)
                      for k, v in gate["by_reason"].items()},
        "thresholds_version": thresholds.get("version"),
    }
    counts = defaultdict(int)
    for r in rows:
        counts[r.get("kind")] += 1
        if r.get("lighting") == "low":
            counts["low_light"] += 1
    summary = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "split": args.split, "n_rows": len(rows), "counts": dict(counts),
        "model": provider.default_model, "cache_mode": settings.cache_mode,
        "per_field": per_field, "gate": gate_summary,
        "calibration": {"n_answered": len(pairs), "adjusted": cal, "adjusted_ece": ece, "adjusted_auroc": conf_auc,
                        "n_paired": len(both), "raw_model": raw_cal, "raw_ece": raw_ece, "raw_auroc": raw_auc,
                        "adjusted_on_paired": adj_same_cal,
                        "adjusted_on_paired_ece": adj_same_ece, "adjusted_on_paired_auroc": adj_same_auc,
                        "abstentions": {"n": len(abstained),
                                        "correct": sum(x["correct"] for x in abstained)}},
        "worst_failures": worst,
        "cost": {"n_calls": len(costs), "total_usd": round(sum(costs), 4),
                 "median_call_latency_ms": round(statistics.median(lats), 1) if lats else None},
    }
    out = args.out
    write_json(out / "summary.json", summary)
    with (out / "predictions.jsonl").open("w", encoding="utf-8") as fh:
        for p in preds_out:
            fh.write(json.dumps(p, default=str) + "\n")
    with (out / "field_results.jsonl").open("w", encoding="utf-8") as fh:
        for x in field_results:
            fh.write(json.dumps(x, default=lambda o: None) + "\n")
    print(render(summary))
    if not args.no_report:
        write_report(render(summary))


def _pct(v):
    return "-" if v is None else f"{v:.0%}"


def render(s: dict) -> str:
    L = [f"_Generated {s['generated_at']} · split `{s['split']}` · {s['n_rows']} frames "
         f"({', '.join(f'{k}: {v}' for k, v in s['counts'].items())}) · model `{s['model']}` · cache `{s['cache_mode']}`_", ""]
    L += ["### Extraction accuracy per field", "",
          "| Field | Accuracy | n | Normal light | Low light | Abstained | Extra |", "|---|---|---|---|---|---|---|"]
    for k, e in s["per_field"].items():
        extra = []
        if "mean_cer" in e:
            extra.append(f"CER {e['mean_cer']:.2f}")
        if "size_mape" in e:
            extra.append(f"MAPE {e['size_mape']:.0%}, median APE {e['size_median_ape']:.0%}")
        L.append(f"| `{k}` | **{_pct(e['accuracy'])}** | {e['n']} | {_pct(e['normal_light'][0])} (n={e['normal_light'][1]}) "
                 f"| {_pct(e['low_light'][0])} (n={e['low_light'][1]}) | {_pct(e['abstain_rate'])} | {'; '.join(extra)} |")
    g = s["gate"]
    L += ["", "### Capture quality gate", "",
          f"Thresholds `{g['thresholds_version']}`. Bad frames caught: **{_pct(g['recall_bad_frames'])}** "
          f"(TP {g['tp']}, FN {g['fn']}). Usable frames wrongly rejected: **{_pct(g['false_reject_rate'])}** "
          f"(FP {g['fp']}, TN {g['tn']}).", "", "| Defect | Caught | n |", "|---|---|---|"]
    for k, v in g["by_reason"].items():
        L.append(f"| {k} | {_pct(v['recall'])} | {v['n']} |")
    c = s["calibration"]
    r3 = lambda v: "-" if v is None else round(v, 3)  # noqa: E731
    L += ["", "### Confidence calibration", "",
          f"On the {c['n_paired']} answers where the model reported its own confidence: AUROC (does confidence "
          f"separate right from wrong?) adjusted **{r3(c['adjusted_on_paired_auroc'])}** vs raw model "
          f"**{r3(c['raw_auroc'])}**; ECE adjusted {r3(c['adjusted_on_paired_ece'])} vs raw {r3(c['raw_ece'])}. "
          f"All {c['n_answered']} answers: AUROC {r3(c['adjusted_auroc'])}, ECE {r3(c['adjusted_ece'])}. "
          f"Abstentions (null answers, excluded above): {c['abstentions']['n']}, of which "
          f"{c['abstentions']['correct']} were correct (nothing legible to read).", "",
          "Same answers in both columns (the paired subset): each answer lands in a bin by its adjusted "
          "confidence on the left and by the model's raw confidence on the right.", "",
          "| Confidence bin | n (adjusted) | Accuracy (adjusted) | n (raw) | Accuracy (raw) |", "|---|---|---|---|---|"]
    raw = {b["bin"]: b for b in c["raw_model"]}
    for b in c["adjusted_on_paired"]:
        rb = raw.get(b["bin"], {})
        L.append(f"| {b['bin']} | {b['n']} | {_pct(b['accuracy'])} | {rb.get('n', '-')} | {_pct(rb.get('accuracy'))} |")
    L += ["", "### Five worst failures (confidently wrong first)", "",
          "| # | Frame | Field | Predicted | Truth | Conf | Likely cause |", "|---|---|---|---|---|---|---|"]
    for i, w in enumerate(s["worst_failures"], 1):
        cause = w.get("verified_cause") or "; ".join(w.get("causes") or [])
        L.append(f"| {i} | `{w['id']}` | {w['kind']}.{w['field']} | `{w['pred']}` | `{w['truth']}` | {w['confidence']:.2f} | {cause} |")
    co = s["cost"]
    L += ["", f"Model calls: {co['n_calls']}, total ${co['total_usd']}, median call latency {co['median_call_latency_ms']} ms.", ""]
    return "\n".join(L)


def write_report(section: str) -> None:
    text = REPORT.read_text(encoding="utf-8") if REPORT.exists() else f"# Eval report\n\n{BEGIN}\n{END}\n"
    if BEGIN not in text or END not in text.split(BEGIN, 1)[1]:
        text = text.replace(BEGIN, "") + f"\n{BEGIN}\n{END}\n"
    head, rest = text.split(BEGIN, 1)
    _, tail = rest.split(END, 1)
    REPORT.write_text(f"{head}{BEGIN}\n{section}\n{END}{tail}", encoding="utf-8")
    print(f"updated {REPORT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
