"""Regression tests for defects found in code review (each test names the failure it pins)."""
import datetime as dt
import json
import sys
from pathlib import Path

import pytest

from app import validators as V
from app.config import load_settings
from app.extractors.common import parse_json
from app.line_items import build_line_items
from app.pipeline import run_extraction
from app.record import build_record
from app.storage import Store, valid_id

from .conftest import DAMAGE_REPLY, NAMEPLATE_REPLY, NOTE_REPLY, FakeProvider

TODAY = dt.date(2026, 6, 1)


def settings(tmp_path):
    return load_settings(cache_mode="off", model="fake", data_dir=tmp_path, cache_dir=tmp_path / "c")


def run(kind, reply, meta_extra=None, tmp_path=None, image=b"x"):
    from io import BytesIO

    from PIL import Image
    buf = BytesIO()
    Image.new("RGB", (640, 480), (120, 120, 120)).save(buf, format="JPEG")
    prov = FakeProvider({"nameplate": reply, "damage": reply, "note": reply})
    meta = {"type": kind, "image": {"width": 640, "height": 480}, **(meta_extra or {})}
    return run_extraction(prov, settings(tmp_path), meta, buf.getvalue(), today=TODAY)


# ---------------------------------------------------------------- confidence must go DOWN when wrong

def test_short_brand_does_not_match_inside_other_words(tmp_path):
    reply = dict(NAMEPLATE_REPLY, make={"value": "GE", "confidence": 0.6})
    ex = run("nameplate", reply, {"ocr": {"text": "WHIRLPOOL  VOLTAGE 120V", "blocks": []}}, tmp_path)
    assert ex["fields"]["make"]["confidence"] < 0.6


def test_serial_near_match_is_disagreement(tmp_path):
    reply = dict(NAMEPLATE_REPLY, serial={"value": "1012A012345", "confidence": 0.8})
    ex = run("nameplate", reply, {"ocr": {"text": "SERIAL 1O12A0I2345", "blocks": []}}, tmp_path)
    assert ex["fields"]["serial"]["confidence"] < 0.8


def test_date_decoded_from_serial_capped_by_serial(tmp_path):
    reply = dict(NAMEPLATE_REPLY, legibility="poor",
                 serial={"value": "1012A012345", "confidence": 0.2},
                 manufacture_date={"value": "2010-03", "confidence": 0.9, "source": "decoded_from_serial"})
    ex = run("nameplate", reply, {}, tmp_path)
    assert ex["fields"]["manufacture_date"]["confidence"] <= ex["fields"]["serial"]["confidence"] + 1e-9


def test_bradford_white_cycle_and_no_future():
    assert V.decode_serial_date("Bradford White", "CM123", dt.date(2026, 6, 1)) == (2006, 12)
    assert V.dates_agree("Bradford White", 2026, 2006)
    assert not V.dates_agree("A. O. Smith", 2026, 2006)


def test_not_a_nameplate_lowers_everything(tmp_path):
    reply = dict(NAMEPLATE_REPLY, is_nameplate=False)
    ex = run("nameplate", reply, {}, tmp_path)
    assert ex["fields"]["make"]["confidence"] < 0.6


def test_damage_contradictions(tmp_path):
    ex = run("damage", dict(DAMAGE_REPLY, damage_type={"value": "alien_goo", "confidence": 0.95}), {}, tmp_path)
    assert ex["fields"]["damage_type"]["value"] == "other" and ex["fields"]["damage_type"]["confidence"] <= 0.5
    ex = run("damage", dict(DAMAGE_REPLY, damage_present=False), {}, tmp_path)
    f = ex["fields"]
    assert f["damage_type"]["value"] == "none" and f["size_sqft"]["value"] is None and f["severity"]["value"] is None


# ---------------------------------------------------------------- malformed replies never crash / never sink a record

@pytest.mark.parametrize("bad", [
    ["not", "a", "dict"],
    {"reference_objects": ["outlet_cover"], "damage_type": "water_stain"},
    {"legibility": 3, "make": {"value": "Rheem", "confidence": "high", "evidence": ["RHEEM"]}},
    {"category": {"value": ["kitchen"], "confidence": "0.9"}, "room": {"value": {"a": 1}}},
])
def test_malformed_replies_become_errors_or_values_not_crashes(tmp_path, bad):
    for kind in ("nameplate", "damage", "note"):
        meta = {"note_text": "subfloor soft"} if kind == "note" else {}
        ex = run(kind, bad, meta, tmp_path)
        json.dumps(ex)   # serialisable
        for f in ex.get("fields", {}).values():
            assert f["raw_confidence"] is None or isinstance(f["raw_confidence"], float)
            assert f["evidence"] is None or isinstance(f["evidence"], str)
            assert isinstance(f["value"], (str, int, float, bool, dict, type(None)))


def test_parse_json_prose_with_braces():
    assert parse_json('Sure! {"a": 1} hope that helps {smile}') == {"a": 1}


def test_valid_id_rejects_newline():
    assert not valid_id("abcd\n") and valid_id("cap_1234")


# ---------------------------------------------------------------- line items

def _cap(cid, ctype, fields, extra=None):
    return {"capture_id": cid, "type": ctype, "status": "accepted", "command": {"slots": {}},
            "extraction": {"status": "done", "fields": fields, "extra": extra or {}}}


def fv(v, c=0.9):
    return {"value": v, "confidence": c}


def test_drying_has_sources_even_without_surface_items():
    caps = [_cap("d1", "damage", {"damage_type": fv("water_stain"), "surface": fv("other"), "room": fv("attic"),
                                  "size_sqft": fv(3)})]
    items = build_line_items(caps, 2026)
    assert items and all(i["derived_from"] for i in items)


def test_merge_does_not_double_count_drying():
    one = [_cap("c1", "damage", {"damage_type": fv("sagging"), "surface": fv("ceiling"), "room": fv("hall"),
                                 "severity": fv("severe"), "size_sqft": fv(40)})]
    two = one + [_cap("c2", "damage", {"damage_type": fv("sagging"), "surface": fv("ceiling"), "room": fv("hall"),
                                       "severity": fv("severe"), "size_sqft": fv(40)})]
    mover = lambda items: next(i["quantity"] for i in items if i["code"] == "AIRMOVER-DAY")  # noqa: E731
    # each capture adds 60 sq ft of R&R + 60 antimicrobial = 120 wet sq ft
    assert mover(build_line_items(one, 2026)) == (1 + 120 // 50) * 3
    assert mover(build_line_items(two, 2026)) == (1 + 240 // 50) * 3


@pytest.mark.parametrize("text,code,expected", [
    ("water heater looks new, no leak", "WH-INSPECT-EA", False),
    ("water heater leaking at the base", "WH-INSPECT-EA", True),
    ("subfloor is solid, does not give", "SUBFLR-INSPECT-EA", False),
    ("no mold under the sink", "ANTIMICROB-SF", False),
    ("musty smell behind the drywall", "ANTIMICROB-SF", True),
])
def test_note_rules_respect_negation(text, code, expected):
    comp = "water heater" if "heater" in text else ("subfloor" if "subfloor" in text else None)
    caps = [_cap("n1", "note", {"component": fv(comp), "condition": fv(None, 0), "text": fv(text, 1.0)})]
    assert (code in {i["code"] for i in build_line_items(caps, 2026)}) is expected


def test_implausible_date_no_replacement():
    caps = [_cap("d1", "damage", {"damage_type": fv("water_stain"), "surface": fv("wall"), "room": fv("k"), "size_sqft": fv(2)}),
            _cap("p1", "nameplate", {"appliance_type": fv("water_heater"), "manufacture_date": fv("199")})]
    assert "WH-RR-EA" not in {i["code"] for i in build_line_items(caps, 2026)}


# ---------------------------------------------------------------- storage / record

def _meta(job, cid, seq=1, **kw):
    return {"job_id": job, "capture_id": cid, "seq": seq, "type": "note", "status": "accepted",
            "captured_at": "2026-11-25T10:00:00+00:00", "command": {"transcript": "note x"},
            "note_text": "x", **kw}


def test_stale_extraction_is_not_committed(tmp_path):
    st = Store(tmp_path)
    _, h1 = st.put_capture("job_abcd", "cap_0001", _meta("job_abcd", "cap_0001"), None, {"received_at": "t"})
    _, h2 = st.put_capture("job_abcd", "cap_0001", _meta("job_abcd", "cap_0001", note_text="y"), None, {"received_at": "t"})
    assert h1 != h2
    assert not st.commit_extraction("job_abcd", "cap_0001", h1, {"fields": {}}, "done")
    assert st.capture("job_abcd", "cap_0001")["server"]["extraction_status"] == "pending"


def test_record_latency_independent_of_rebuild_time(tmp_path):
    st = Store(tmp_path)
    st.put_capture("job_abcd", "cap_0001", _meta("job_abcd", "cap_0001"), None,
                   {"received_at": "2026-11-25T10:00:01+00:00", "clock_skew_s": 0.0})
    h = st.capture("job_abcd", "cap_0001")["server"]["content_hash"]
    st.commit_extraction("job_abcd", "cap_0001", h, {"fields": {}, "extracted_at": "2026-11-25T10:00:03+00:00"}, "done")
    st.put_manifest("job_abcd", {"job_id": "job_abcd", "capture_ids": ["cap_0001"], "ended_at": "2026-11-25T10:00:02+00:00",
                                 "received_at": "2026-11-25T10:00:02+00:00", "clock_skew_s": 0.0})
    a = build_record(st, "job_abcd")["processing"]["latency"]
    b = build_record(st, "job_abcd")["processing"]["latency"]
    assert a["last_capture_to_record_s"] == b["last_capture_to_record_s"] == 3.0


def test_bad_value_gives_flagged_record_not_no_record(tmp_path):
    st = Store(tmp_path)
    st.put_capture("job_abcd", "cap_0001", _meta("job_abcd", "cap_0001", status="kept"), None, {"received_at": "t"})
    rec = build_record(st, "job_abcd")
    assert rec["status"] == "partial" and "validation_error" in rec


# ---------------------------------------------------------------- eval scoring

def test_eval_scoring_edge_cases():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
    from run_eval import has_todo, score_field
    assert score_field("nameplate", "manufacture_date", "MFG", "03/2010") is False
    assert score_field("nameplate", "manufacture_date", "2010-03", "2010") is True
    assert score_field("damage", "size_sqft", 3.0, 0) is False
    assert score_field("note", "location", "near the cabinet", "by the cabinet") is True
    assert has_todo({"damage_type": ["water_stain", "TODO"]})


# ---------------------------------------------------------------- second review round

@pytest.mark.parametrize("text,comp,cond,code", [
    ("water heater drain valve is dripping", "drain valve", "dripping", "WH-INSPECT-EA"),
    ("water heater tank is leaking at the base", "tank", "leaking", "WH-INSPECT-EA"),
    ("new leak at the water heater", "water heater", "new leak", "WH-INSPECT-EA"),
    ("subfloor is soft near the dry wall", "subfloor", "soft", "SUBFLR-INSPECT-EA"),
    ("floor by the toilet, subfloor feels soft", "floor", "soft", "SUBFLR-INSPECT-EA"),
])
def test_note_rules_common_phrasings(text, comp, cond, code):
    caps = [_cap("n1", "note", {"component": fv(comp), "condition": fv(cond, 0.8), "text": fv(text, 1.0)})]
    assert code in {i["code"] for i in build_line_items(caps, 2026)}


def test_handlers_do_not_block_event_loop():
    import inspect

    import app.main as main
    for fn in (main.put_capture, main.put_manifest, main.get_record, main.reprocess):
        assert not inspect.iscoroutinefunction(fn), fn.__name__


def test_manifest_resend_keeps_received_at_and_inflight_dedupe(tmp_path, monkeypatch, fake_provider):
    import importlib
    import threading

    from fastapi.testclient import TestClient
    monkeypatch.setenv("FC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FC_CACHE_MODE", "off")
    monkeypatch.setenv("FC_MODEL", "fake-model")
    import app.main as main
    importlib.reload(main)

    gate = threading.Event()
    calls = []

    class Slow:
        default_model = "fake"

        def complete(self, **kw):
            calls.append(1)
            gate.wait(5)
            return fake_provider.complete(**kw)
    main.provider = Slow()
    c = TestClient(main.app)
    job = "job_resend_01"
    m = {"job_id": job, "capture_ids": ["cap_note_0001"], "session_events": []}
    assert c.put(f"/v1/jobs/{job}/manifest", json=m).json()["status"] == "stored"
    first = main.store.manifest(job)["received_at"]
    assert c.put(f"/v1/jobs/{job}/manifest", json=m).json()["status"] == "duplicate"
    assert main.store.manifest(job)["received_at"] == first
    meta = {"job_id": job, "capture_id": "cap_note_0001", "seq": 1, "type": "note", "status": "accepted",
            "captured_at": "2026-11-25T10:00:00+00:00", "command": {"transcript": "note x"}, "note_text": "x"}
    c.put(f"/v1/jobs/{job}/captures/cap_note_0001", data={"meta": json.dumps(meta)})
    for _ in range(3):
        c.post(f"/v1/jobs/{job}/reprocess")        # while the extraction is still in flight
    gate.set()
    import time
    for _ in range(100):                            # wait for the extraction (and any rerun) to finish
        if not main._inflight and main.store.capture(job, "cap_note_0001")["server"].get("extraction_status") == "done":
            break
        time.sleep(0.05)
    time.sleep(0.3)
    assert len(calls) == 1                          # one paid call, not four
    assert main.store.capture(job, "cap_note_0001")["server"]["calls_ledger"]


def test_eval_free_text_negation_and_relations():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
    from run_eval import score_field
    assert score_field("note", "condition", "not soft", "soft") is False
    assert score_field("note", "location", "next to the sink", "under the sink") is False
    assert score_field("note", "location", "near the cabinet", "by the cabinet") is True
    assert score_field("damage", "size_sqft", 3, "5 sq ft") is False
