"""One real call per capture type to check the provider settings in backend/.env before any data
collection: key, model id, image input, JSON replies, token cap, price, latency.

    .venv\\Scripts\\python tools\\smoke_provider.py                      # note + a synthetic test image
    .venv\\Scripts\\python tools\\smoke_provider.py label.jpg            # also read a real label photo
    .venv\\Scripts\\python tools\\smoke_provider.py wall.jpg --kind damage

Uses the cache in "off" mode, so nothing is written to eval/cache. Costs a few cents at paid
prices, nothing on a free tier. Exit code 1 if any call fails.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import quality as Q  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.pipeline import run_extraction  # noqa: E402
from app.providers import build_provider  # noqa: E402


def show(title: str, ex: dict) -> bool:
    print(f"\n== {title}")
    for c in ex.get("calls") or []:
        print(f"   call: model={c.get('model')} in={c.get('input_tokens')} out={c.get('output_tokens')} "
              f"latency={c.get('latency_ms')} ms cost=${c.get('cost_usd')}")
    if ex.get("error"):
        print(f"   ERROR: {ex['error']}")
        return False
    for name, f in (ex.get("fields") or {}).items():
        if isinstance(f, dict):
            print(f"   {name:<22} {json.dumps(f.get('value'), ensure_ascii=False)[:70]:<72} "
                  f"conf={f.get('confidence')}")
    if ex.get("notes"):
        print(f"   notes: {ex['notes']}")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", nargs="?", help="a photo (JPEG/PNG); default: a synthetic test image")
    ap.add_argument("--kind", choices=["nameplate", "damage"], default="nameplate")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    settings = load_settings(cache_mode="off")
    print(f"endpoint {settings.base_url}\nmodel    {settings.model or '(FC_MODEL not set)'}"
          f"   text model {settings.text_model or '-'}\nprices   ${settings.price_input_per_mtok} in / "
          f"${settings.price_output_per_mtok} out per 1M tokens   json_mode={settings.json_mode} "
          f"min_output_tokens={settings.min_output_tokens} image_detail={settings.image_detail or 'omitted'} "
          f"reasoning_effort={settings.reasoning_effort or 'default'}")
    if not settings.api_key:
        print("\nFC_API_KEY is empty: put your key in backend/.env")
        return 1
    try:
        provider = build_provider(settings)
    except Exception as e:  # noqa: BLE001
        print(f"\ncannot build provider: {e}")
        return 1
    thresholds = Q.load_thresholds()
    ok = True

    note = {"type": "note", "note_text": "subfloor soft by the dishwasher, about two feet out",
            "context": {"current_room": "kitchen"}, "command": {"asr_confidence": 0.9}}
    ok &= show("note (text only)", run_extraction(provider, settings, note, None, thresholds=thresholds))

    path = Path(args.image) if args.image else ROOT / "shared" / "golden" / "checker_1280x720.png"
    if not path.is_file():
        print(f"\nno such image: {path}")
        return 1
    m = Q.compute_metrics(path, thresholds["downscale_long_side"]).to_dict()
    meta = {"type": args.kind, "image": {"width": m["width"], "height": m["height"]},
            "quality": {"metrics": m, "flagged_reasons": []}}
    if args.kind == "damage":
        meta["command"] = {"transcript": "capture damage kitchen north wall",
                           "slots": {"room": "kitchen", "surface": "north wall"}}
    title = f"{args.kind} ({path.name})" + ("" if args.image else ": synthetic checkerboard, expect empty fields")
    ok &= show(title, run_extraction(provider, settings, meta, path.read_bytes(), thresholds=thresholds))

    print("\nOK: the provider settings work." if ok else
          "\nFAILED. Common fixes: wrong FC_MODEL id; HTTP 400 mentioning response_format -> FC_JSON_MODE=0; "
          "mentioning detail -> FC_IMAGE_DETAIL=none; empty reply -> raise FC_MIN_OUTPUT_TOKENS; "
          "HTTP 429 -> free-tier limit, wait a minute or raise FC_MAX_RETRIES.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
