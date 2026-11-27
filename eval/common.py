"""Shared helpers for the eval scripts."""
from __future__ import annotations

import json
import sys
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
sys.path.insert(0, str(ROOT / "backend"))

LABELS = EVAL_DIR / "labels.jsonl"
DATASET = EVAL_DIR / "dataset"
RESULTS = EVAL_DIR / "results"


def load_labels(path: Path = LABELS) -> list[dict]:
    rows = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise SystemExit(f"{path}:{i}: bad JSON: {e}")
    return rows


def frame_path(row: dict) -> Path:
    p = Path(row["file"])
    return p if p.is_absolute() else EVAL_DIR / p


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
