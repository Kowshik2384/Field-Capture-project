"""Capture processing: run the extractor for a stored capture and save the result."""
from __future__ import annotations

import datetime as dt
import logging
import time

from . import quality as Q
from .extractors import EXTRACTORS, NEEDS_IMAGE
from .providers import ProviderError
from .storage import Store

log = logging.getLogger("fieldcapture.pipeline")


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def run_extraction(provider, settings, meta: dict, image: bytes | None, today: dt.date | None = None,
                   thresholds: dict | None = None) -> dict:
    """Pure function used by both the API and the eval harness. Never raises: any failure becomes
    {"error": ...} with the paid calls preserved, so one bad reply can't sink a job or an eval run."""
    ctype = meta.get("type")
    fn = EXTRACTORS.get(ctype)
    if fn is None:
        return {"capture_type": ctype, "fields": {}, "calls": [], "error": f"no extractor for type '{ctype}'"}
    if NEEDS_IMAGE.get(ctype) and not image:
        return {"capture_type": ctype, "fields": {}, "calls": [], "error": "capture has no image"}
    t0 = time.perf_counter()
    thresholds = thresholds or Q.load_thresholds()
    try:
        res = fn(provider, image, meta, settings, today=today, thresholds=thresholds).to_dict()
    except ProviderError as e:
        res = {"capture_type": ctype, "fields": {}, "calls": list(getattr(e, "calls", []) or []),
               "error": f"provider: {e}"}
    except Exception as e:  # noqa: BLE001 - malformed model output, corrupt image, ...
        log.exception("extraction crashed for type %s", ctype)
        res = {"capture_type": ctype, "fields": {}, "calls": list(getattr(e, "calls", []) or []),
               "error": f"{type(e).__name__}: {e}"}
    res["processing_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return res


def process_capture(store: Store, provider, settings, job_id: str, capture_id: str) -> dict | None:
    cap = store.capture(job_id, capture_id)
    if cap is None:
        return None
    meta = cap["meta"]
    content_hash = cap["server"].get("content_hash")
    if meta.get("status", "accepted") != "accepted":
        store.update_server(job_id, capture_id, only_if_hash=content_hash, extraction_status="skipped_rejected")
        return None
    image = cap["image_path"].read_bytes() if cap["image_path"] else None
    if not store.update_server(job_id, capture_id, only_if_hash=content_hash, extraction_status="running",
                               extraction_started_at=utcnow()):
        return None   # replaced since we read it: the newer upload has its own extraction queued
    result = run_extraction(provider, settings, meta, image)
    result["extracted_at"] = utcnow()
    store.add_calls(job_id, capture_id, result.get("calls") or [])   # money spent, committed or not
    status = "error" if result.get("error") else "done"
    if not store.commit_extraction(job_id, capture_id, content_hash, result, status):
        log.info("discarded stale extraction for %s/%s (capture was replaced)", job_id, capture_id)
        return None
    if status == "error":
        log.warning("extraction failed for %s/%s: %s", job_id, capture_id, result["error"])
    return result
