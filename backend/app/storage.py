"""Filesystem job store. One folder per job; every write is write-temp-then-rename (atomic).

data/jobs/<job_id>/
  manifest.json                    sent by the phone when the tech ends the job
  captures/<capture_id>/meta.json  capture metadata from the phone
  captures/<capture_id>/image.jpg  evidence frame (absent for notes)
  captures/<capture_id>/server.json  receive time, clock skew, content hash, extraction status
  captures/<capture_id>/extraction.json  (carries the content_hash it was computed from)
  record.json                      latest built job record

Windows notes: os.replace fails with PermissionError while another thread has the target open
(readers included), so writes use a unique temp file and both writes and reads retry briefly.
Every read-modify-write of a job's files happens under that job's lock.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

_ID = re.compile(r"[A-Za-z0-9_-]{4,64}")
_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()
_RETRIES = 12
_RETRY_SLEEP_S = 0.03


def valid_id(s: str) -> bool:
    return bool(_ID.fullmatch(s or ""))


def job_lock(job_id: str) -> threading.RLock:
    with _locks_guard:
        return _locks.setdefault(job_id, threading.RLock())


def _retry(fn):
    for attempt in range(_RETRIES):
        try:
            return fn()
        except PermissionError:
            if attempt == _RETRIES - 1:
                raise
            time.sleep(_RETRY_SLEEP_S * (attempt + 1))


def write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        _retry(lambda: os.replace(tmp, path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json(path: Path, obj) -> None:
    write_bytes(path, json.dumps(obj, indent=2, ensure_ascii=False).encode("utf-8"))


def read_json(path: Path, default=None):
    def _read():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default
    return _retry(_read)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        (self.root / "jobs").mkdir(parents=True, exist_ok=True)

    def job_dir(self, job_id: str) -> Path:
        return self.root / "jobs" / job_id

    def cap_dir(self, job_id: str, capture_id: str) -> Path:
        return self.job_dir(job_id) / "captures" / capture_id

    def list_jobs(self) -> list[str]:
        return sorted(p.name for p in (self.root / "jobs").iterdir() if p.is_dir())

    def list_captures(self, job_id: str) -> list[str]:
        d = self.job_dir(job_id) / "captures"
        return sorted(p.name for p in d.iterdir() if p.is_dir() and (p / "meta.json").exists()) if d.exists() else []

    def put_capture(self, job_id: str, capture_id: str, meta: dict, image: bytes | None,
                    server_info: dict) -> tuple[str, str]:
        """Idempotent. Returns (result, content_hash); result is 'created' | 'duplicate' | 'replaced'."""
        new_hash = sha256(json.dumps(meta, sort_keys=True).encode() + (image or b""))
        with job_lock(job_id):
            d = self.cap_dir(job_id, capture_id)
            old = read_json(d / "server.json")
            if old and old.get("content_hash") == new_hash:
                return "duplicate", new_hash
            if image is not None:
                write_bytes(d / "image.jpg", image)
            write_json(d / "meta.json", meta)
            info = dict(server_info, content_hash=new_hash, extraction_status="pending")
            if old:
                info["first_received_at"] = old.get("first_received_at") or old.get("received_at")
                if old.get("calls_ledger"):
                    info["calls_ledger"] = old["calls_ledger"]   # money already spent stays on the books
            write_json(d / "server.json", info)
            return ("replaced" if old else "created"), new_hash

    def capture(self, job_id: str, capture_id: str) -> dict | None:
        d = self.cap_dir(job_id, capture_id)
        with job_lock(job_id):
            meta = read_json(d / "meta.json")
            if meta is None:
                return None
            return {
                "meta": meta,
                "server": read_json(d / "server.json", {}),
                "extraction": read_json(d / "extraction.json"),
                "image_path": (d / "image.jpg") if (d / "image.jpg").exists() else None,
            }

    def update_server(self, job_id: str, capture_id: str, only_if_hash: str | None = None, **kv) -> bool:
        """Read-modify-write server.json under the job lock. With only_if_hash, skip (and return
        False) when the capture was replaced by a newer upload in the meantime."""
        with job_lock(job_id):
            p = self.cap_dir(job_id, capture_id) / "server.json"
            info = read_json(p, {})
            if only_if_hash is not None and info.get("content_hash") != only_if_hash:
                return False
            info.update(kv)
            write_json(p, info)
            return True

    def commit_extraction(self, job_id: str, capture_id: str, content_hash: str, extraction: dict,
                          status: str) -> bool:
        """Store an extraction only if it was computed from the capture's current content."""
        with job_lock(job_id):
            p = self.cap_dir(job_id, capture_id) / "server.json"
            info = read_json(p, {})
            if info.get("content_hash") != content_hash:
                return False
            write_json(self.cap_dir(job_id, capture_id) / "extraction.json", dict(extraction, content_hash=content_hash))
            info.update(extraction_status=status, extracted_at=extraction.get("extracted_at"))
            write_json(p, info)
            return True

    def add_calls(self, job_id: str, capture_id: str, calls: list[dict]) -> None:
        """Append paid model calls to the capture's cost ledger (kept even if a result is discarded)."""
        if not calls:
            return
        with job_lock(job_id):
            p = self.cap_dir(job_id, capture_id) / "server.json"
            info = read_json(p, {})
            info["calls_ledger"] = list(info.get("calls_ledger") or []) + list(calls)
            write_json(p, info)

    def put_manifest(self, job_id: str, manifest: dict) -> None:
        with job_lock(job_id):
            write_json(self.job_dir(job_id) / "manifest.json", manifest)

    def manifest(self, job_id: str) -> dict | None:
        return read_json(self.job_dir(job_id) / "manifest.json")

    def put_record(self, job_id: str, record: dict) -> None:
        with job_lock(job_id):
            write_json(self.job_dir(job_id) / "record.json", record)

    def record(self, job_id: str) -> dict | None:
        return read_json(self.job_dir(job_id) / "record.json")
