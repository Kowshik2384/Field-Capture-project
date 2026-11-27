"""End-to-end API flow with a fake provider: upload (incl. duplicate + out-of-order manifest) -> record."""
import datetime as dt
import hashlib
import io
import json
import time

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image


def _jpeg() -> bytes:
    rng = np.random.default_rng(7)
    buf = io.BytesIO()
    Image.fromarray(rng.integers(0, 256, (480, 640, 3), dtype=np.uint8)).save(buf, format="JPEG")
    return buf.getvalue()


def _meta(job, cid, seq, ctype, img=None, **kw):
    m = {"job_id": job, "capture_id": cid, "seq": seq, "type": ctype, "status": "accepted", "attempt": 1,
         "captured_at": dt.datetime.now(dt.timezone.utc).isoformat(),
         "command": {"transcript": kw.get("transcript", ""), "slots": kw.get("slots", {}),
                     "voice_source": "phone_speech", "asr_confidence": None},
         "device": {"frame_source": "stream_frame"},
         "quality": {"verdict": "pass", "reasons": [], "flagged_reasons": [], "metrics": {"mean_luma": 120}}}
    if img is not None:
        m["image"] = {"width": 640, "height": 480, "sha256": hashlib.sha256(img).hexdigest()}
    if ctype == "note":
        m["note_text"] = kw.get("note_text", "")
        m["context"] = {"current_room": "kitchen"}
    return m


def test_flow(tmp_path, monkeypatch, fake_provider):
    monkeypatch.setenv("FC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FC_CACHE_MODE", "off")
    monkeypatch.setenv("FC_MODEL", "fake-model")
    import importlib

    import app.main as main
    importlib.reload(main)
    main.provider = fake_provider
    client = TestClient(main.app)
    job = "job_test_0001"
    img = _jpeg()

    # manifest first (phone came back online and the manifest raced ahead of captures)
    manifest = {"job_id": job, "started_at": "2026-11-25T10:00:00Z", "ended_at": "2026-11-25T10:05:00Z",
                "capture_ids": ["cap_np_0001", "cap_dm_0001", "cap_nt_0001", "cap_dm_rej1"],
                "session_events": [{"t": "2026-11-25T10:01:00Z", "type": "disconnected"},
                                   {"t": "2026-11-25T10:01:20Z", "type": "reconnected"}],
                "voice_source": "phone_speech"}
    r = client.put(f"/v1/jobs/{job}/manifest", json=manifest)
    assert r.status_code == 200 and len(r.json()["missing_captures"]) == 4

    def put(meta, image=None):
        files = {"image": ("image.jpg", image, "image/jpeg")} if image else None
        return client.put(f"/v1/jobs/{job}/captures/{meta['capture_id']}", data={"meta": json.dumps(meta)}, files=files)

    np_meta = _meta(job, "cap_np_0001", 1, "nameplate", img, transcript="capture nameplate")
    assert put(np_meta, img).json()["status"] == "created"
    assert put(np_meta, img).json()["status"] == "duplicate"           # retry after lost ACK
    rej = _meta(job, "cap_dm_rej1", 2, "damage", img, slots={"room": "kitchen", "surface": "north wall"})
    rej["status"] = "rejected"
    put(rej, img)
    dm = _meta(job, "cap_dm_0001", 2, "damage", img, transcript="capture damage kitchen north wall",
               slots={"room": "kitchen", "surface": "north wall", "surface_category": "wall"})
    dm["attempt"] = 2
    dm["retake_of"] = "cap_dm_rej1"
    put(dm, img)
    put(_meta(job, "cap_nt_0001", 3, "note", note_text="subfloor soft by the cabinet"))

    bad = dict(np_meta, capture_id="cap_np_0002")
    bad["image"] = dict(bad["image"], sha256="0" * 64)
    assert client.put(f"/v1/jobs/{job}/captures/cap_np_0002", data={"meta": json.dumps(bad)},
                      files={"image": ("i.jpg", img, "image/jpeg")}).status_code == 409

    rec = None
    for _ in range(100):
        r = client.get(f"/v1/jobs/{job}/record")
        rec = r.json()
        if r.status_code == 200:
            break
        time.sleep(0.05)
    assert rec["status"] == "complete", rec.get("pending_extractions")
    assert rec["summary"]["n_accepted"] == 3 and rec["summary"]["n_rejected"] == 1
    assert rec["session"]["disconnect_count"] == 1
    eq = rec["equipment"][0]
    assert eq["make"]["value"] == "A. O. Smith" and eq["serial"]["value"] == "1012A012345"
    assert rec["damage"][0]["size_method"] == "reference:outlet_cover"
    codes = {li["code"] for li in rec["line_items"]}
    assert "DRY-RR-SF" in codes and "SUBFLR-INSPECT-EA" in codes
    assert rec["processing"]["n_model_calls"] == 3
    # rejected capture is kept as evidence but never extracted
    rej_entry = next(c for c in rec["captures"] if c["capture_id"] == "cap_dm_rej1")
    assert rej_entry["extraction"] is None
