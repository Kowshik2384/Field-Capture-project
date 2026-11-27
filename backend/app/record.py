"""Assemble the job record (schema: app/schema/job_record.schema.json)."""
from __future__ import annotations

import datetime as dt
import json
import statistics
from pathlib import Path

import jsonschema

from .line_items import build_line_items
from .pipeline import utcnow
from .storage import Store

SCHEMA_VERSION = "1.0.0"
SCHEMA = json.loads((Path(__file__).parent / "schema" / "job_record.schema.json").read_text(encoding="utf-8"))
LOW_CONF = 0.6


def _ts(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _secs(a: dt.datetime | None, b: dt.datetime | None) -> float | None:
    return round((b - a).total_seconds(), 3) if a and b else None


def _fv(fields: dict, name: str) -> dict:
    f = fields.get(name) or {}
    return {"value": f.get("value"), "confidence": f.get("confidence", 0.0)}


def _int(v, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _capture_entry(job_id: str, cid: str, cap: dict, job_skew: float | None) -> dict:
    meta, server, ex = cap["meta"], cap["server"], cap["extraction"]
    # An extraction computed from an older upload of this capture is stale: treat as pending.
    if ex is not None and ex.get("content_hash") not in (None, server.get("content_hash")):
        ex = None
    cmd = meta.get("command") or {}
    slots = cmd.get("slots") or {}
    # Per-job skew (min over requests) - a single request's skew also contains its upload time.
    skew = job_skew if job_skew is not None else float(server.get("clock_skew_s") or 0.0)
    captured = _ts(meta.get("captured_at"))
    captured_srv = captured + dt.timedelta(seconds=skew) if captured else None
    received = _ts(server.get("first_received_at") or server.get("received_at"))
    extracted = _ts(server.get("extracted_at"))
    img = meta.get("image") or {}
    q = meta.get("quality") or {}
    ex_status = server.get("extraction_status", "pending")
    if ex is None and ex_status in ("done", "error"):
        ex_status = "pending"
    return {
        "capture_id": cid,
        "seq": _int(meta.get("seq"), 0),
        "type": meta.get("type"),
        "status": meta.get("status", "accepted"),
        "attempt": max(1, _int(meta.get("attempt"), 1)),
        "retake_of": meta.get("retake_of"),
        "captured_at": meta.get("captured_at"),
        "room": slots.get("room"),
        "surface": slots.get("surface"),
        "command": {
            "transcript": cmd.get("transcript"),
            "voice_source": cmd.get("voice_source"),
            "asr_confidence": cmd.get("asr_confidence"),
        },
        "evidence": {
            "image": f"captures/{cid}/image.jpg" if cap["image_path"] else None,
            "width": img.get("width"),
            "height": img.get("height"),
            "sha256": img.get("sha256"),
            "frame_source": (meta.get("device") or {}).get("frame_source"),
        } if meta.get("type") != "note" else None,
        "quality": {
            "verdict": q.get("verdict"),
            "reasons": q.get("reasons") or [],
            "flagged_reasons": q.get("flagged_reasons") or [],
            "metrics": q.get("metrics") or {},
            "thresholds_version": q.get("thresholds_version"),
        } if meta.get("type") != "note" else None,
        "extraction": {
            "status": ex_status,
            "fields": (ex or {}).get("fields") or {},
            "extra": (ex or {}).get("extra") or {},
            "warnings": (ex or {}).get("warnings") or [],
            "error": (ex or {}).get("error"),
        } if meta.get("status", "accepted") == "accepted" else None,
        "timing": {
            "captured_at_server_clock": captured_srv.isoformat() if captured_srv else None,
            "received_at": received.isoformat() if received else None,
            "extracted_at": extracted.isoformat() if extracted else None,
            "queue_delay_s": _secs(captured_srv, received),
            "processing_s": _secs(received, extracted),
            "capture_to_extracted_s": _secs(captured_srv, extracted),
        },
        # every paid call for this capture (incl. retries and discarded stale runs), if recorded
        "_calls": server.get("calls_ledger") or (ex or {}).get("calls") or [],
        "_prompt_version": ((ex or {}).get("extra") or {}).get("prompt_version"),
    }


def build_record(store: Store, job_id: str, settings=None) -> dict:
    manifest = store.manifest(job_id) or {}
    present = set(store.list_captures(job_id))
    expected = set(manifest.get("capture_ids") or [])
    missing = sorted(expected - present)
    raw = [(cid, c) for cid, c in ((cid, store.capture(job_id, cid)) for cid in sorted(present)) if c]
    # Clock skew per job = the smallest (server - client) seen: a request's own skew also includes
    # its upload time, and the tiniest request (a note, the manifest) is the closest to true skew.
    skews = [float(c["server"]["clock_skew_s"]) for _, c in raw if c["server"].get("clock_skew_s") is not None]
    if manifest.get("clock_skew_s") is not None:
        skews.append(float(manifest["clock_skew_s"]))
    job_skew = min(skews) if skews else None
    caps = [_capture_entry(job_id, cid, c, job_skew) for cid, c in raw]
    caps.sort(key=lambda c: (c["seq"], c["attempt"]))
    accepted = [c for c in caps if c["status"] == "accepted"]
    pending = [c["capture_id"] for c in accepted if c["extraction"] and c["extraction"]["status"] in ("pending", "running")]

    today_year = dt.date.today().year
    li_input = [{**c, "extraction": c["extraction"]} for c in accepted if c["extraction"] and c["extraction"]["status"] == "done"]
    line_items = build_line_items(li_input, today_year)

    equipment, damage, notes, flags = [], [], [], []
    for c in accepted:
        f = (c["extraction"] or {}).get("fields") or {}
        st = (c["extraction"] or {}).get("status")
        if st == "error":
            flags.append({"capture_id": c["capture_id"], "severity": "warn",
                          "message": f"extraction failed: {(c['extraction'] or {}).get('error')}"})
        for r in (c["quality"] or {}).get("flagged_reasons") or []:
            flags.append({"capture_id": c["capture_id"], "severity": "warn",
                          "message": f"accepted after retakes despite '{r}' - check evidence"})
        for name, fv in f.items():
            if fv.get("value") is not None and (fv.get("confidence") or 0) < LOW_CONF and name not in ("likely_asr_error",):
                flags.append({"capture_id": c["capture_id"], "severity": "info",
                              "message": f"{c['type']}.{name} = {fv.get('value')!r} has low confidence {fv.get('confidence')}"})
        if c["type"] == "nameplate":
            equipment.append({"capture_id": c["capture_id"], "room": c["room"],
                              **{k: _fv(f, k) for k in ("appliance_type", "make", "model", "serial", "manufacture_date")}})
        elif c["type"] == "damage":
            damage.append({"capture_id": c["capture_id"],
                           **{k: _fv(f, k) for k in ("room", "surface", "damage_type", "severity", "size_sqft")},
                           "size_method": ((c["extraction"] or {}).get("extra") or {}).get("size", {}).get("method")})
        elif c["type"] == "note":
            notes.append({"capture_id": c["capture_id"],
                          **{k: _fv(f, k) for k in ("text", "category", "component", "condition", "location", "room")}})
    for mid in missing:
        flags.append({"capture_id": mid, "severity": "warn", "message": "listed in manifest but not uploaded yet"})

    calls = [call for c in caps for call in c.pop("_calls")]
    prompt_versions = sorted({pv for c in caps if (pv := c.pop("_prompt_version"))})
    lat = [c["timing"]["capture_to_extracted_s"] for c in accepted if c["timing"]["capture_to_extracted_s"] is not None]
    proc = [c["timing"]["processing_s"] for c in accepted if c["timing"]["processing_s"] is not None]
    events = [e for e in (manifest.get("session_events") or []) if isinstance(e, dict)]
    generated = utcnow()
    # "Record ready" = when its last input arrived (last extraction or the manifest), not when this
    # copy was rebuilt - rebuilding later must not make the pipeline look slower.
    ready_points = [_ts(c["timing"]["extracted_at"]) for c in accepted if c["timing"]["extracted_at"]]
    ready_points.append(_ts(manifest.get("received_at")))
    ready = max((t for t in ready_points if t), default=None)
    last_cap = max((_ts(c["timing"]["captured_at_server_clock"]) for c in caps if c["timing"]["captured_at_server_clock"]), default=None)
    ended_srv = _ts(manifest.get("ended_at"))
    if ended_srv and job_skew is not None:
        ended_srv = ended_srv + dt.timedelta(seconds=job_skew)

    rooms = sorted({str(c["room"]) for c in caps if c["room"]} | {str(n["room"]["value"]) for n in notes if n["room"]["value"]})
    status = "complete" if manifest and not missing and not pending else "partial"
    record = {
        "schema_version": SCHEMA_VERSION,
        "job_id": job_id,
        "status": status,
        "generated_at": generated,
        "job": {
            "started_at": manifest.get("started_at"),
            "ended_at": manifest.get("ended_at"),
            "tech_id": manifest.get("tech_id"),
            "label": manifest.get("label"),
            "app_version": manifest.get("app_version"),
            "device": manifest.get("device") or {},
        },
        "session": {
            "events": events,
            "pause_count": sum(1 for e in events if e.get("type") == "paused"),
            "disconnect_count": sum(1 for e in events if e.get("type") == "disconnected"),
            "reconnect_count": sum(1 for e in events if e.get("type") == "reconnected"),
            "voice_source": manifest.get("voice_source"),
        },
        "summary": {
            "rooms": rooms,
            "n_captures": len(caps),
            "n_accepted": len(accepted),
            "n_rejected": len(caps) - len(accepted),
            "n_line_items": len(line_items),
            "n_review_flags": len(flags),
        },
        "equipment": equipment,
        "damage": damage,
        "notes": notes,
        "line_items": line_items,
        "review_flags": flags,
        "missing_captures": missing,
        "pending_extractions": pending,
        "captures": caps,
        "processing": {
            "models": sorted({c["model"] for c in calls}),
            "prompt_versions": prompt_versions,
            "n_model_calls": len(calls),
            "n_cached_calls": sum(1 for c in calls if c.get("cached")),
            "input_tokens": sum(c["input_tokens"] for c in calls),
            "output_tokens": sum(c["output_tokens"] for c in calls),
            "cost_usd": round(sum(c["cost_usd"] for c in calls), 6),
            "latency": {
                "capture_to_extracted_s_median": round(statistics.median(lat), 3) if lat else None,
                "capture_to_extracted_s_max": round(max(lat), 3) if lat else None,
                "processing_s_median": round(statistics.median(proc), 3) if proc else None,
                "record_ready_at": ready.isoformat() if ready and status == "complete" else None,
                "last_capture_to_record_s": _secs(last_cap, ready) if status == "complete" else None,
                "job_end_to_record_s": _secs(ended_srv, ready) if status == "complete" else None,
                "clock_skew_s": job_skew,
            },
            "pricing_configured": bool(settings and (settings.price_input_per_mtok or settings.price_output_per_mtok)),
        },
    }
    try:
        jsonschema.validate(record, SCHEMA)
    except jsonschema.ValidationError as e:
        # Never lose a job over one malformed value: keep the record, mark it, say where.
        record["status"] = "partial"
        record["validation_error"] = f"{e.message} at {e.json_path}"
        record["review_flags"].append({"capture_id": None, "severity": "warn",
                                       "message": f"record failed schema validation: {e.message} at {e.json_path}"})
    return record
