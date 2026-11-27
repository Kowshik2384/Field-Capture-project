"""FieldCapture back-office API.

The phone uploads each capture as soon as it has signal (idempotent PUT keyed by client UUID),
then the job manifest when the tech ends the job. Extraction runs in the background as captures
arrive, so by the time the tech walks out most of the record is already built.

Status codes the phone relies on (android/.../sync/Sync.kt):
  2xx  stored / duplicate                    -> mark uploaded
  409  image hash mismatch (truncated upload) -> retry (the phone parks it after a few tries)
  422  metadata the server can never accept   -> park the item, surface an error, don't block the queue

Concurrency: route handlers are plain `def` (FastAPI runs them in its thread pool) so file I/O,
locks and record builds never block the event loop. Each job has a generation counter bumped on
every change; GET /record serves the stored record when it is current and otherwise rebuilds once
(concurrent GETs wait for that single rebuild instead of each doing their own).

Run:  uvicorn app.main:app --host 0.0.0.0 --port 8000   (from backend/)
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import logging
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .config import load_settings
from .pipeline import process_capture, utcnow
from .providers import build_provider, resolve_replay_settings
from .record import build_record
from .storage import Store, job_lock, sha256, valid_id

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("fieldcapture.api")

settings = resolve_replay_settings(load_settings())
store = Store(settings.data_dir)
provider = build_provider(settings)
executor = ThreadPoolExecutor(max_workers=4)   # extraction calls run in parallel across captures
if not (settings.price_input_per_mtok or settings.price_output_per_mtok):
    log.warning("FC_PRICE_* not set: cost_usd in job records will read $0")


# ------------------------------------------------------------------ input contracts

class _Open(BaseModel):
    model_config = ConfigDict(extra="allow")


class CommandIn(_Open):
    transcript: str = ""
    voice_source: str | None = None
    asr_confidence: float | None = None
    slots: dict[str, str | None] = Field(default_factory=dict)
    slot_confidence: dict[str, float] = Field(default_factory=dict)


class ImageIn(_Open):
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    sha256: str | None = None


class CaptureMetaIn(_Open):
    job_id: str
    capture_id: str
    seq: int
    type: str = Field(pattern=r"^[a-z_]{2,32}$")
    status: Literal["accepted", "rejected"] = "accepted"
    attempt: int = Field(default=1, ge=1)
    retake_of: str | None = None
    captured_at: str | None = None
    command: CommandIn = Field(default_factory=CommandIn)
    image: ImageIn | None = None
    note_text: str | None = None


class EventIn(_Open):
    t: str
    type: str
    detail: Any = ""


class ManifestIn(_Open):
    job_id: str
    capture_ids: list[str] = Field(default_factory=list)
    session_events: list[EventIn] = Field(default_factory=list)


# ------------------------------------------------------------------ job generations / in-flight work

_state_lock = threading.Lock()
_generation: dict[str, int] = {}          # bumped on every change to a job
_inflight: set[tuple[str, str]] = set()   # (job, capture) being extracted right now
_rerun: set[tuple[str, str]] = set()      # replaced while in flight: run again when done


def _bump(job_id: str) -> None:
    with _state_lock:
        _generation[job_id] = _generation.get(job_id, 0) + 1


def _gen(job_id: str) -> int:
    with _state_lock:
        # unknown after a restart: start at 1 so a stored record (built_generation 0/absent) is stale
        return _generation.setdefault(job_id, 1)


def _submit(job_id: str, capture_id: str, rerun_if_busy: bool = False) -> bool:
    """Queue an extraction unless one is already queued/running for this capture. If it is and
    the capture was just REPLACED (rerun_if_busy), run once more afterwards for the new content;
    a reprocess of an in-flight capture is simply a no-op (no duplicate paid call)."""
    key = (job_id, capture_id)
    with _state_lock:
        if key in _inflight:
            if rerun_if_busy:
                _rerun.add(key)
            return False
        _inflight.add(key)
    executor.submit(_process_then_rebuild, job_id, capture_id)
    return True


# ------------------------------------------------------------------ helpers

def _auth(token: str | None) -> None:
    if settings.api_token and not hmac.compare_digest((token or "").encode(), settings.api_token.encode()):
        raise HTTPException(401, "bad token")


MAX_DIAGNOSTICS_BYTES = 5 * 1024 * 1024


def _ids(job_id: str, capture_id: str | None = None) -> None:
    if not valid_id(job_id) or (capture_id is not None and not valid_id(capture_id)):
        raise HTTPException(400, "bad id")


def _skew(client_time: str | None) -> float | None:
    """Server minus client clock, seconds. Includes this request's upload time; the record
    builder takes the minimum over a job's requests to get close to the true skew."""
    if not client_time:
        return None
    try:
        c = dt.datetime.fromisoformat(client_time.replace("Z", "+00:00"))
        if c.tzinfo is None:
            c = c.replace(tzinfo=dt.timezone.utc)
        return round((dt.datetime.now(dt.timezone.utc) - c).total_seconds(), 3)
    except ValueError:
        return None


def _current_record(job_id: str, force: bool = False) -> dict | None:
    """Stored record if it reflects the job's current generation, else rebuild (single-flight:
    whoever holds the job lock rebuilds; the others then find a current record). Never raises."""
    try:
        if not force:   # fast path, no lock: a current stored record needs no rebuild
            rec = store.record(job_id)
            if rec is not None and rec.get("build_generation") == _gen(job_id):
                return rec
        with job_lock(job_id):
            gen = _gen(job_id)
            rec = store.record(job_id)
            if rec is not None and not force and rec.get("build_generation") == gen:
                return rec   # someone else rebuilt while we waited
            rec = build_record(store, job_id, settings)
            rec["build_generation"] = gen
            store.put_record(job_id, rec)
            return rec
    except Exception:  # noqa: BLE001
        log.exception("record build failed for %s", job_id)
        return None


def _process_then_rebuild(job_id: str, capture_id: str) -> None:
    key = (job_id, capture_id)
    try:
        process_capture(store, provider, settings, job_id, capture_id)
    except Exception as e:  # noqa: BLE001
        log.exception("processing failed for %s/%s", job_id, capture_id)
        store.update_server(job_id, capture_id, extraction_status="error", extraction_error=str(e))
    finally:
        with _state_lock:
            _inflight.discard(key)
            again = key in _rerun
            _rerun.discard(key)
    _bump(job_id)
    if again:
        _submit(job_id, capture_id)
    else:
        _current_record(job_id)


def _resubmit_unfinished(job_id: str, statuses=("pending", "running", "error")) -> int:
    n = 0
    for cid in store.list_captures(job_id):
        cap = store.capture(job_id, cid)
        if cap and cap["meta"].get("status", "accepted") == "accepted" \
                and cap["server"].get("extraction_status", "pending") in statuses:
            n += _submit(job_id, cid)
    return n


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Captures left pending/running by a crash or restart are picked up again.
    resumed = sum(_resubmit_unfinished(j, ("pending", "running")) for j in store.list_jobs())
    if resumed:
        log.info("resumed %d unfinished extractions", resumed)
    yield


app = FastAPI(title="FieldCapture back office", version="1.0.0", lifespan=lifespan)


# ------------------------------------------------------------------ routes

@app.get("/healthz")
def healthz():
    return {"ok": True, "model": provider.default_model, "cache_mode": settings.cache_mode, "time": utcnow()}


@app.post("/v1/diagnostics")
async def post_diagnostics(request: Request, x_fc_token: str | None = Header(None)):
    """The phone's "Send logs" button: its own logcat + last crash, saved as one text file under
    data/diagnostics/ so a build can be debugged without a USB cable or adb."""
    _auth(x_fc_token)
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > MAX_DIAGNOSTICS_BYTES:
        raise HTTPException(413, "diagnostics too large")
    body = await request.body()
    if len(body) > MAX_DIAGNOSTICS_BYTES:
        raise HTTPException(413, "diagnostics too large")
    if not body.strip():
        raise HTTPException(400, "empty diagnostics")
    d = settings.data_dir / "diagnostics"
    d.mkdir(parents=True, exist_ok=True)
    name = f"{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{secrets.token_hex(3)}.txt"
    (d / name).write_bytes(body)
    log.info("diagnostics saved: %s (%d bytes)", name, len(body))
    return {"saved": f"diagnostics/{name}", "bytes": len(body)}


@app.put("/v1/jobs/{job_id}/captures/{capture_id}")
def put_capture(job_id: str, capture_id: str, meta: str = Form(...),
                image: UploadFile | None = File(None),
                x_fc_token: str | None = Header(None), x_fc_client_time: str | None = Header(None)):
    _auth(x_fc_token)
    _ids(job_id, capture_id)
    try:
        meta_obj = json.loads(meta)
        parsed = CaptureMetaIn.model_validate(meta_obj)
    except json.JSONDecodeError:
        raise HTTPException(422, "meta is not JSON")
    except ValidationError as e:
        raise HTTPException(422, f"meta rejected: {e.errors()[:3]}")
    if parsed.capture_id != capture_id or parsed.job_id != job_id:
        raise HTTPException(422, "ids in meta do not match the URL")
    data = image.file.read() if image is not None else None
    if data is not None and parsed.image is None:
        raise HTTPException(422, "image attached but meta.image is missing")
    if data is not None and parsed.image.sha256 not in (None, sha256(data)):
        raise HTTPException(409, "image sha256 mismatch (truncated upload?) - retry")
    result, _ = store.put_capture(job_id, capture_id, meta_obj, data, {
        "received_at": utcnow(), "clock_skew_s": _skew(x_fc_client_time),
    })
    if result != "duplicate":
        _bump(job_id)
        _submit(job_id, capture_id, rerun_if_busy=True)
    return {"status": result}


def _manifest_hash(m: dict) -> str:
    body = {k: v for k, v in m.items() if k not in ("received_at", "clock_skew_s", "content_hash")}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


@app.put("/v1/jobs/{job_id}/manifest")
def put_manifest(job_id: str, manifest: dict,
                 x_fc_token: str | None = Header(None), x_fc_client_time: str | None = Header(None)):
    _auth(x_fc_token)
    _ids(job_id)
    try:
        parsed = ManifestIn.model_validate(manifest)
    except ValidationError as e:
        raise HTTPException(422, f"manifest rejected: {e.errors()[:3]}")
    if parsed.job_id != job_id:
        raise HTTPException(422, "job_id mismatch")
    h = _manifest_hash(manifest)
    with job_lock(job_id):
        old = store.manifest(job_id)
        if old and old.get("content_hash") == h:
            status = "duplicate"     # a re-send must not move "received_at" (latency) or the skew
        else:
            manifest.update(content_hash=h, clock_skew_s=_skew(x_fc_client_time), received_at=utcnow())
            store.put_manifest(job_id, manifest)
            status = "stored"
    if status == "stored":
        _bump(job_id)
        executor.submit(_current_record, job_id)   # build in the background, not in this request
    missing = sorted(set(parsed.capture_ids) - set(store.list_captures(job_id)))
    return {"status": status, "missing_captures": missing}


@app.get("/v1/jobs")
def list_jobs(x_fc_token: str | None = Header(None), token: str | None = Query(None)):
    _auth(x_fc_token or token)
    out = []
    for j in store.list_jobs():
        r = store.record(j) or {}
        out.append({"job_id": j, "status": r.get("status", "no_record"), "generated_at": r.get("generated_at")})
    return out


@app.get("/v1/jobs/{job_id}/record")
def get_record(job_id: str, x_fc_token: str | None = Header(None), token: str | None = Query(None)):
    """Current record: the stored one if nothing changed since it was built, else rebuilt once.
    ?token= works too, so the record opens in a browser (the X-FC-Token header is the normal way)."""
    _auth(x_fc_token or token)
    _ids(job_id)
    if not store.list_captures(job_id) and store.manifest(job_id) is None:
        raise HTTPException(404, "unknown job")
    rec = _current_record(job_id)
    if rec is None:
        raise HTTPException(500, "record build failed - see server log")
    return JSONResponse(rec, status_code=200 if rec["status"] == "complete" else 202)


@app.post("/v1/jobs/{job_id}/reprocess")
def reprocess(job_id: str, x_fc_token: str | None = Header(None)):
    """Re-run extraction for captures that errored or were interrupted (e.g. provider down).
    Captures already queued or running are not submitted twice."""
    _auth(x_fc_token)
    _ids(job_id)
    n = _resubmit_unfinished(job_id)
    if n == 0:
        _current_record(job_id, force=True)
    return {"resubmitted": n}


@app.get("/v1/jobs/{job_id}/captures/{capture_id}/image.jpg")
def get_image(job_id: str, capture_id: str, x_fc_token: str | None = Header(None),
              token: str | None = Query(None)):
    _auth(x_fc_token or token)
    _ids(job_id, capture_id)
    cap = store.capture(job_id, capture_id)
    if not cap or not cap["image_path"]:
        raise HTTPException(404)
    return FileResponse(cap["image_path"], media_type="image/jpeg")
