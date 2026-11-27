"""Map observations -> draft line items with deterministic, explainable rules.

The model never picks codes. It reports what it sees (type, surface, size); these rules turn that
into quantities, so every line item can be traced to a capture and a rule a person can read.
Quantities are drafts for a human estimator: anything resting on a low-confidence field is
marked needs_review.
"""
from __future__ import annotations

import dataclasses
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from .validators import check_date

CATALOG: dict[str, dict] = yaml.safe_load((Path(__file__).with_name("line_items.yaml")).read_text(encoding="utf-8"))

WATER_TYPES = {"water_stain", "active_leak", "swelling", "mold_suspected", "rot", "sagging", "standing_water"}
DEFAULT_SQFT = 4.0          # used when size is unknown; flagged for review
DRY_DAYS = 3                # typical drying duration for a draft (real jobs use moisture readings)
REVIEW_BELOW = 0.6


@dataclass
class LineItem:
    code: str
    description: str
    unit: str
    quantity: float
    confidence: float
    room: str | None
    derived_from: list[str]
    rationale: str
    needs_review: bool = False
    review_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["quantity"] = round(self.quantity, 1)
        d["confidence"] = round(self.confidence, 3)
        return d


def _item(code: str, qty: float, conf: float, room, sources, why: str, review: list[str] | None = None) -> LineItem:
    c = CATALOG[code]
    review = list(review or [])
    if conf < REVIEW_BELOW:
        review.append(f"confidence {conf:.2f} < {REVIEW_BELOW}")
    return LineItem(code, c["description"], c["unit"], qty, conf, room, list(sources), why,
                    needs_review=bool(review), review_reasons=review)


def _f(fields: dict, name: str):
    f = fields.get(name) or {}
    return f.get("value"), float(f.get("confidence") or 0.0)


def _round_sf(x: float) -> float:
    """Round repair area up to whole sq ft, with a 4 sq ft minimum (smallest practical cut)."""
    return float(max(4, math.ceil(x)))


def items_for_damage(cap: dict) -> list[LineItem]:
    fields = (cap.get("extraction") or {}).get("fields") or {}
    extra = (cap.get("extraction") or {}).get("extra") or {}
    cid = cap["capture_id"]
    dtype, c_type = _f(fields, "damage_type")
    if not dtype or dtype == "none":
        return []
    room, _ = _f(fields, "room")
    surface, c_surf = _f(fields, "surface")
    sev, _ = _f(fields, "severity")
    sqft, c_size = _f(fields, "size_sqft")
    review: list[str] = []
    if sqft is None:
        sqft, c_size = DEFAULT_SQFT, 0.3
        review.append("size unknown - default 4 sq ft")
    cat = _surface_category(surface, extra.get("surface_observed"))
    base_conf = min(c_type, c_surf if surface else 0.5)
    qconf = min(base_conf, c_size)            # quantity confidence is limited by size
    out: list[LineItem] = []
    area = _round_sf(sqft * 1.5)              # cut 1.5x the visible box: damage wicks past the stain
    water = dtype in WATER_TYPES
    heavy = dtype in {"swelling", "rot", "mold_suspected", "active_leak", "sagging"} or sev in ("moderate", "severe")

    if cat == "wall":
        if dtype in {"hole", "crack"} and sqft <= 2:
            out.append(_item("DRY-PATCH-EA", 1, base_conf, room, [cid], f"{dtype} <= 2 sq ft on wall", review))
            out.append(_item("PAINT-WALL-SF", _round_sf(sqft * 4), qconf, room, [cid], "paint patched area + blend", review))
        elif heavy or dtype in {"hole", "crack"}:
            out.append(_item("DRY-RR-SF", area, qconf, room, [cid], f"{dtype} ({sev or 'severity ?'}) on wall: R&R 1.5x visible area", review))
            out.append(_item("PAINT-WALL-SF", area * 2, qconf, room, [cid], "seal + paint repaired area and blend", review))
            if water:
                out.append(_item("ANTIMICROB-SF", area, qconf, room, [cid], "water-affected drywall cavity", review))
            if extra.get("touches_floor_line"):
                w_in = (extra.get("size") or {}).get("width_in")
                lf = max(4.0, math.ceil((w_in or 36) / 12 * 1.5))
                out.append(_item("BASE-RR-LF", lf, min(qconf, 0.6), room, [cid], "damage reaches floor line", review))
        else:
            out.append(_item("PAINT-WALL-SF", _round_sf(sqft * 3), qconf, room, [cid], f"{dtype} (minor): stain-block + paint", review))
    elif cat == "ceiling":
        if heavy:
            out.append(_item("CEIL-RR-SF", area, qconf, room, [cid], f"{dtype} ({sev}) on ceiling: R&R", review))
            out.append(_item("PAINT-CEIL-SF", area * 2, qconf, room, [cid], "paint repaired ceiling + blend", review))
            out.append(_item("ANTIMICROB-SF", area, qconf, room, [cid], "water-affected ceiling cavity", review))
        else:
            out.append(_item("PAINT-CEIL-SF", _round_sf(sqft * 3), qconf, room, [cid], f"{dtype} (minor) on ceiling: stain-block + paint", review))
    elif cat == "baseboard":
        w_in = (extra.get("size") or {}).get("width_in")
        lf = max(4.0, math.ceil((w_in or 36) / 12 * 1.5))
        out.append(_item("BASE-RR-LF", lf, qconf, room, [cid], f"{dtype} on baseboard: R&R 1.5x visible run", review))
        if water:
            out.append(_item("ANTIMICROB-SF", _round_sf(lf * 0.5), qconf, room, [cid], "wall cavity behind wet baseboard", review))
    elif cat in ("floor", "subfloor", "cabinet"):
        if dtype in {"standing_water", "active_leak"}:
            out.append(_item("WTR-EXTRACT-SF", _round_sf(sqft * 2), qconf, room, [cid], "standing water / active leak on floor", review))
        out.append(_item("SUBFLR-INSPECT-EA", 1, base_conf, room, [cid], f"{dtype} at {cat}: probe subfloor", review))
        if dtype in {"rot", "swelling"} and sev == "severe":
            out.append(_item("SUBFLR-RR-SF", area, min(qconf, 0.5), room, [cid], "severe rot/swelling: subfloor R&R likely", review + ["confirm with probe"]))
    if dtype == "mold_suspected":
        out.append(_item("MOLD-REMED-SF", area, min(qconf, 0.5), room, [cid], "suspected growth; confirm by test", review + ["mold not lab-confirmed"]))
    return out


def _surface_category(surface: str | None, observed: str | None) -> str | None:
    if surface:
        s = surface.lower()
        for key in ("ceiling", "subfloor", "baseboard", "floor", "cabinet"):
            if key in s:
                return key
        if "wall" in s or s in ("window", "door"):
            return "wall"
    return observed


SOFT_WORDS = ("soft", "spongy", "springy", "gives", "give", "rotten", "rot", "bouncy", "deflects")
LEAK_WORDS = ("leak", "leaking", "leaks", "drip", "dripping", "drips", "wet", "puddle", "seeping", "weeping")
MOLD_WORDS = ("mold", "mould", "musty", "mildew")
# Real negators only ("new leak", "dry wall", "fine crack" are not negations).
NEGATORS = {"no", "not", "never", "without", "none", "isn't", "isnt", "doesn't", "doesnt", "don't", "dont",
            "aren't", "arent", "wasn't", "wasnt", "won't", "cannot", "can't", "cant"}
SUBFLOOR = ("subfloor", "sub floor", "sub-floor")
HEATER = ("water heater", "hot water tank", "geyser", "boiler")


def _said(words: tuple[str, ...], text: str) -> bool:
    """A keyword counts unless a negator appears in the 4 words before it, in the same clause
    ("no leak", "does not give", "isn't soft")."""
    for clause in re.split(r"[.,;]| but ", text.lower()):
        toks = re.findall(r"[a-z']+", clause)
        for i, t in enumerate(toks):
            if t in words and not any(w in NEGATORS or w.endswith("n't") for w in toks[max(0, i - 4):i]):
                return True
    return False


def _mentions(phrases: tuple[str, ...], *texts: str) -> bool:
    return any(p in t for p in phrases for t in texts if t)


def items_for_note(cap: dict) -> list[LineItem]:
    fields = (cap.get("extraction") or {}).get("fields") or {}
    cid = cap["capture_id"]
    comp, cc = _f(fields, "component")
    cond, cd = _f(fields, "condition")
    room, _ = _f(fields, "room")
    text = str((fields.get("text") or {}).get("value") or "").lower()
    comp_s, cond_s = str(comp or "").lower(), str(cond or "").lower()
    conf = min(cc, cd) if cond else min(cc or 0.5, 0.5)
    out: list[LineItem] = []
    # Component OR sentence names the element; condition OR sentence describes the problem.
    if _mentions(SUBFLOOR, comp_s, text) and (_said(SOFT_WORDS, cond_s) or _said(SOFT_WORDS, text)):
        out.append(_item("SUBFLR-INSPECT-EA", 1, conf, room, [cid], f"note: subfloor {cond or 'soft'}"))
    if (_mentions(HEATER, comp_s, text) or comp_s in ("heater", "tank")) and \
            (_said(LEAK_WORDS, cond_s) or _said(LEAK_WORDS, text)):
        out.append(_item("WH-INSPECT-EA", 1, conf, room, [cid], f"note: water heater {cond or 'leak'}"))
    if _said(MOLD_WORDS, cond_s) or _said(MOLD_WORDS, text):
        out.append(_item("ANTIMICROB-SF", DEFAULT_SQFT * 4, 0.4, room, [cid], "note mentions mold/musty odor",
                         ["area not measured"]))
    return out


def items_for_nameplate(cap: dict, job_has_water: bool, today_year: int) -> list[LineItem]:
    fields = (cap.get("extraction") or {}).get("fields") or {}
    cid = cap["capture_id"]
    at, _ = _f(fields, "appliance_type")
    if at != "water_heater":
        return []
    room = (cap.get("command") or {}).get("slots", {}).get("room") or cap.get("room")
    out = [_item("WH-INSPECT-EA", 1, 0.8, room, [cid], "water heater documented on a water-loss job")]
    date, dc = _f(fields, "manufacture_date")
    if date and job_has_water and check_date(str(date)).ok:
        try:
            age = today_year - int(str(date)[:4])
        except ValueError:
            age = None
        if age is not None and age >= 12:
            out.append(_item("WH-RR-EA", 1, min(0.5, dc), room, [cid],
                             f"unit ~{age} years old (tank life typically 8-12 yrs) on a water-loss job",
                             ["replacement is a judgement call; confirm leak source"]))
    return out


def drying_equipment(damage_items: list[LineItem], rooms_with_water: set[str],
                     water_capture_ids: list[str]) -> list[LineItem]:
    if not rooms_with_water:
        return []
    wet_sf = sum(i.quantity for i in damage_items if i.unit == "SF" and i.code in
                 ("DRY-RR-SF", "CEIL-RR-SF", "WTR-EXTRACT-SF", "ANTIMICROB-SF"))
    n_rooms = len(rooms_with_water)
    movers = n_rooms + int(wet_sf // 50)
    dehus = max(1, math.ceil(n_rooms / 2))
    srcs = sorted({s for i in damage_items for s in i.derived_from} | set(water_capture_ids))
    conf = 0.5
    why = f"{n_rooms} wet room(s), ~{wet_sf:.0f} sq ft affected; {DRY_DAYS}-day draft"
    return [
        _item("AIRMOVER-DAY", movers * DRY_DAYS, conf, None, srcs, why, ["drying days need moisture readings"]),
        _item("DEHU-DAY", dehus * DRY_DAYS, conf, None, srcs, why, ["drying days need moisture readings"]),
    ]


def merge(items: list[LineItem]) -> list[LineItem]:
    """Same code + room -> one line, quantities summed, confidence = min."""
    merged: dict[tuple, LineItem] = {}
    for it in items:
        key = (it.code, it.room)
        if key in merged:
            m = merged[key]
            if it.code == "WH-INSPECT-EA":
                m.quantity = max(m.quantity, it.quantity)   # one inspection per heater location
            else:
                m.quantity += it.quantity
            m.confidence = min(m.confidence, it.confidence)
            m.derived_from = sorted(set(m.derived_from) | set(it.derived_from))
            m.rationale = m.rationale if it.rationale in m.rationale else f"{m.rationale}; {it.rationale}"
            m.review_reasons = sorted(set(m.review_reasons) | set(it.review_reasons))
            m.needs_review = m.needs_review or it.needs_review
        else:
            merged[key] = dataclasses.replace(it, derived_from=list(it.derived_from),
                                              review_reasons=list(it.review_reasons))
    return list(merged.values())


def build_line_items(captures: list[dict], today_year: int) -> list[dict]:
    accepted = [c for c in captures if c.get("status") == "accepted" and c.get("extraction")]
    damage_items: list[LineItem] = []
    rooms_with_water: set[str] = set()
    water_ids: list[str] = []
    for c in accepted:
        if c["type"] == "damage":
            its = items_for_damage(c)
            damage_items.extend(its)
            dtype, _ = _f(c["extraction"]["fields"], "damage_type")
            if dtype in WATER_TYPES:
                room, _ = _f(c["extraction"]["fields"], "room")
                rooms_with_water.add(str(room) if room else "unknown")
                water_ids.append(c["capture_id"])
    other: list[LineItem] = []
    for c in accepted:
        if c["type"] == "note":
            other.extend(items_for_note(c))
        elif c["type"] == "nameplate":
            other.extend(items_for_nameplate(c, bool(rooms_with_water), today_year))
    drying = drying_equipment(damage_items, rooms_with_water, water_ids)   # before merge mutates
    all_items = merge(damage_items + other) + drying
    order = list(CATALOG)
    all_items.sort(key=lambda i: (i.room or "~", order.index(i.code)))
    return [i.to_dict() for i in all_items]
