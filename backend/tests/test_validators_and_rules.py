import datetime as dt

from app import size as S
from app import validators as V
from app.line_items import build_line_items


def test_canonical_make():
    assert V.canonical_make("A.O. SMITH")[0] == "A. O. Smith"
    assert V.canonical_make("Bradford-White")[0] == "Bradford White"
    name, score = V.canonical_make("Acme Heaters")
    assert name == "Acme Heaters" and score < 0.85


def test_code_and_date_checks():
    assert V.check_code("GCV-50 300", "model").ok
    assert not V.check_code("ABCDEF", "serial").ok          # no digits
    assert V.check_date("2010-03", dt.date(2026, 1, 1)).ok
    assert not V.check_date("2031", dt.date(2026, 1, 1)).ok
    assert V.parse_date("2019-13") == (2019, None)


def test_serial_decoders():
    today = dt.date(2026, 6, 1)
    assert V.decode_serial_date("A. O. Smith", "1012A012345", today) == (2010, 3)
    # Bradford White: 'N' -> 1996/2016, 'C' -> March
    assert V.decode_serial_date("Bradford White", "NC1234567", today) == (2016, 3)
    assert V.decode_serial_date("Rheem", "Q123", today) is None


def test_ocr_contains():
    assert V.text_contains("MODEL: GCV-50 300\nSERIAL 1012A012345", "1012A012345")[0]
    exact, ratio = V.text_contains("SERIAL 1O12A012345", "1012A012345")
    assert not exact and ratio > 0.85


def test_size_from_reference():
    # outlet cover is 2.75 x 4.5 in; box 55 x 90 px -> 20 px/in; damage 400 x 600 px -> 20 x 30 in
    est = S.estimate([100, 100, 500, 700], [{"type": "outlet_cover", "bbox": [600, 600, 655, 690]}], 1000, 1000)
    assert est.method == "reference:outlet_cover"
    assert abs(est.width_in - 20) < 0.5 and abs(est.height_in - 30) < 0.5
    assert abs(est.area_sqft - 600 / 144) < 0.1
    fallback = S.estimate([0.1, 0.1, 0.5, 0.5], [], 1000, 1000, model_sqft=3, model_sqft_conf=0.9)
    assert fallback.method == "model_estimate" and fallback.confidence <= 0.4


def _cap(cid, ctype, fields, extra=None, room=None):
    return {"capture_id": cid, "type": ctype, "status": "accepted", "room": room,
            "command": {"slots": {"room": room}},
            "extraction": {"status": "done", "fields": fields, "extra": extra or {}}}


def fv(v, c=0.9):
    return {"value": v, "confidence": c}


def test_line_items_water_wall_and_note():
    caps = [
        _cap("d1", "damage", {"room": fv("kitchen"), "surface": fv("north wall"), "damage_type": fv("water_stain"),
                              "severity": fv("moderate"), "size_sqft": fv(4.0, 0.7)},
             extra={"touches_floor_line": True, "size": {"width_in": 24}}),
        _cap("n1", "note", {"component": fv("subfloor"), "condition": fv("soft"), "room": fv("kitchen"),
                            "text": fv("subfloor soft by the cabinet", 1.0)}),
        _cap("p1", "nameplate", {"appliance_type": fv("water_heater"), "manufacture_date": fv("2009-05", 0.8)},
             room="kitchen"),
    ]
    items = build_line_items(caps, 2026)
    codes = {i["code"] for i in items}
    assert {"DRY-RR-SF", "PAINT-WALL-SF", "ANTIMICROB-SF", "BASE-RR-LF", "SUBFLR-INSPECT-EA",
            "WH-INSPECT-EA", "WH-RR-EA", "AIRMOVER-DAY", "DEHU-DAY"} <= codes
    dry = next(i for i in items if i["code"] == "DRY-RR-SF")
    assert dry["quantity"] == 6 and dry["derived_from"] == ["d1"]
    wh = next(i for i in items if i["code"] == "WH-RR-EA")
    assert wh["needs_review"]
    for i in items:
        assert i["derived_from"] and 0 <= i["confidence"] <= 1


def test_no_damage_no_items():
    caps = [_cap("d1", "damage", {"damage_type": fv("none"), "surface": fv("wall"), "size_sqft": fv(None, 0)})]
    assert build_line_items(caps, 2026) == []
