"""Turn real captures into eval rows with TODO labels for a human to fill in.

Sources (same folder layout on phone and server: jobs/<job>/captures/<id>/{meta.json,image.jpg}):
  python eval/import_captures.py --jobs backend/data/jobs            # uploaded via the backend
  python eval/import_captures.py --jobs pulled/jobs                  # adb-pulled from the phone
  python eval/import_captures.py --images some/folder --kind nameplate --source phone_camera

Every frame keeps its original capture metadata (OCR blocks, voice slots, quality metrics) so the
eval runs the exact pipeline the app ran. Rejected retake attempts are imported too: they are the
best source of real bad frames for the quality gate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

from common import DATASET, LABELS, load_labels

TRUTH_KEYS = {
    "nameplate": {"make": "TODO", "model": "TODO", "serial": "TODO", "manufacture_date": "TODO"},
    "damage": {"room": "TODO", "surface": "TODO", "damage_type": "TODO", "size_sqft": "TODO"},
    "note": {"category": "TODO", "component": "TODO", "condition": "TODO", "location": "TODO"},
}


def split_for(key: str) -> str:
    return "tune" if int(hashlib.sha1(key.encode()).hexdigest(), 16) % 2 == 0 else "test"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=Path)
    ap.add_argument("--images", type=Path)
    ap.add_argument("--kind", choices=["nameplate", "damage", "other"])
    ap.add_argument("--source", default="mock_glasses_stream")
    args = ap.parse_args()

    existing = {r["id"] for r in load_labels()} if LABELS.exists() else set()
    DATASET.mkdir(parents=True, exist_ok=True)
    new_rows = []

    if args.jobs:
        for meta_path in sorted(args.jobs.glob("*/captures/*/meta.json")):
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            kind = meta.get("type")
            rid = f"{kind}_{meta['capture_id']}"   # full id: truncation collides
            if rid in existing:
                continue
            existing.add(rid)
            row = {"id": rid, "kind": kind, "split": split_for(rid),
                   "source": (meta.get("device") or {}).get("frame_source", args.source),
                   "job_id": meta.get("job_id"), "capture_status": meta.get("status")}
            img = meta_path.parent / "image.jpg"
            if img.exists():
                dst = DATASET / f"{rid}.jpg"
                shutil.copyfile(img, dst)
                row["file"] = f"dataset/{dst.name}"
                mean = ((meta.get("quality") or {}).get("metrics") or {}).get("mean_luma")
                row["lighting"] = "low" if mean is not None and mean < 60 else "normal"
                row["usable"] = None
                row["unusable_reasons"] = []
            else:
                row["note_text"] = meta.get("note_text", "")
            row["meta"] = {k: meta.get(k) for k in ("type", "command", "ocr", "image", "context", "note_text", "device", "quality")}
            row["truth"] = dict(TRUTH_KEYS.get(kind, {}))
            new_rows.append(row)
    elif args.images:
        if not args.kind:
            raise SystemExit("--kind is required with --images")
        for p in sorted(args.images.iterdir()):
            if p.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                continue
            rid = f"{args.kind}_{p.stem}"
            if rid in existing:
                continue
            existing.add(rid)
            dst = DATASET / f"{rid}{p.suffix.lower()}"
            shutil.copyfile(p, dst)
            new_rows.append({"id": rid, "kind": args.kind, "split": split_for(rid), "source": args.source,
                             "file": f"dataset/{dst.name}", "lighting": "normal", "usable": None,
                             "unusable_reasons": [], "meta": {"type": args.kind},
                             "truth": dict(TRUTH_KEYS.get(args.kind, {}))})
    else:
        raise SystemExit("give --jobs or --images")

    with LABELS.open("a", encoding="utf-8") as fh:
        for r in new_rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"added {len(new_rows)} rows to {LABELS} - fill in every TODO, 'usable', 'unusable_reasons' and 'lighting'")


if __name__ == "__main__":
    main()
