"""capture damage [room] [surface] -> room, surface, damage type, rough size."""
from __future__ import annotations

import datetime as dt

from .. import confidence as C
from .. import size as S
from ..imaging import prepare_jpeg
from ..providers import ImageInput
from .common import ExtractionResult, FieldValue, as_dict, call_json, clean_str, field_obj, norm_conf

PROMPT_VERSION = "damage-v1"

DAMAGE_TYPES = ["water_stain", "active_leak", "swelling", "mold_suspected", "rot", "crack", "hole",
                "peeling_paint", "sagging", "standing_water", "none", "other"]
SURFACES = ["wall", "ceiling", "floor", "subfloor", "cabinet", "baseboard", "other"]

SYSTEM = """You assess building damage from a single photo for a property-restoration estimator.
Be literal and conservative. Reply with ONE JSON object and nothing else."""

USER_TMPL = """Photo from a technician's smart glasses. The tech said: "{transcript}".
Spoken room: {room}. Spoken surface: {surface}.

Return JSON:
{{
  "damage_present": true|false,
  "damage_type": {{"value": one of {types}, "confidence": 0-1}},
  "secondary_types": [..same enum..],
  "surface_observed": {{"value": one of {surfaces}, "confidence": 0-1}},
  "material": "drywall"|"plaster"|"wood"|"tile"|"carpet"|"vinyl"|"laminate"|"concrete"|"unknown",
  "severity": {{"value": "minor"|"moderate"|"severe", "confidence": 0-1}},
  "damage_bbox": [x0, y0, x1, y1] normalised 0-1 tight box around ALL visible damage, or null,
  "touches_floor_line": true|false,
  "reference_objects": [{{"type": one of {refs}, "bbox": [x0,y0,x1,y1] normalised}}],
  "size_estimate_sqft": {{"value": number|null, "confidence": 0-1}},
  "framing_ok": true|false,
  "notes": "one short sentence"
}}
Rules:
- reference_objects: only objects lying flat on the SAME surface as the damage. Empty list if none.
- size_estimate_sqft: your rough visual estimate of the damage bounding rectangle.
- framing_ok false if the damage is cut off by the frame edge or too small to judge.
- confidence = probability the value is right."""


def extract_damage(provider, image: bytes, meta: dict, settings, today: dt.date | None = None,
                   thresholds: dict | None = None) -> ExtractionResult:
    cmd = as_dict(meta.get("command"))
    slots = as_dict(cmd.get("slots"))
    room, surface = slots.get("room"), slots.get("surface")
    jpeg, sent_size = prepare_jpeg(image, settings.max_image_side)
    user = USER_TMPL.format(transcript=cmd.get("transcript", ""), room=room or "not said",
                            surface=surface or "not said", types=DAMAGE_TYPES, surfaces=SURFACES,
                            refs=list(S.REFERENCE_SIZES_IN))
    data, calls = call_json(provider, system=SYSTEM, user=user, images=[ImageInput(jpeg)])
    res = ExtractionResult("damage", {}, calls=calls,
                           extra={"prompt_version": PROMPT_VERSION, "sent_image_size": list(sent_size)})
    quality = meta.get("quality")
    low_light = (thresholds or {}).get("dark_mean_luma_min", 45.0) * 1.5
    slot_conf = as_dict(cmd.get("slot_confidence"))

    # Room comes from the voice command (the camera can't know "kitchen" reliably).
    room_conf = norm_conf(slot_conf.get("room"))
    res.fields["room"] = FieldValue(room, (room_conf if room_conf is not None else 0.9) if room else 0.0,
                                    source="voice", evidence=cmd.get("transcript"))

    so_val, so_conf, _ = field_obj(data, "surface_observed")
    observed = clean_str(so_val)
    observed_coerced = False
    if observed and observed not in SURFACES:
        observed, observed_coerced = "other", True
    spoken_cat = slots.get("surface_category")
    if surface:
        sc = norm_conf(slot_conf.get("surface"))
        c = C.Conf(sc if sc is not None else 0.9, ["from voice command"])
        if observed and spoken_cat and observed not in (spoken_cat, "other"):
            c.mul(0.6, f"image looks like '{observed}', not '{spoken_cat}'")
        res.fields["surface"] = FieldValue(surface, c.clamp(), source="voice", factors=c.factors,
                                           evidence=f"observed: {observed}")
    else:
        c = C.start(so_conf)
        if observed_coerced:
            c.mul(C.COERCED_VALUE, "model surface outside the allowed list")
        C.apply_quality(c, quality, low_light)
        res.fields["surface"] = FieldValue(observed, c.clamp() if observed else 0.0, raw_confidence=so_conf,
                                           source="model", factors=c.factors)

    dt_val, dt_conf, _ = field_obj(data, "damage_type")
    dtype = clean_str(dt_val)
    c = C.start(dt_conf)
    no_damage = data.get("damage_present") is False
    if dtype and dtype not in DAMAGE_TYPES:
        dtype = "other"
        c.mul(C.COERCED_VALUE, "model damage type outside the allowed list")
    if no_damage:
        if dtype not in (None, "none"):
            # contradiction: "no damage" but a damage type was given - believe neither strongly
            c.mul(C.COERCED_VALUE, f"model said no damage but typed it '{dtype}'")
        dtype = "none"
    C.apply_quality(c, quality, low_light)
    if data.get("framing_ok") is False:
        c.mul(0.8, "model says damage is cut off / too small")
    res.fields["damage_type"] = FieldValue(dtype, c.clamp() if dtype else 0.0, raw_confidence=dt_conf,
                                           factors=c.factors)

    sev_v, sev_c, _ = field_obj(data, "severity")
    sev_v = clean_str(sev_v)
    if sev_v not in ("minor", "moderate", "severe") or no_damage:
        sev_v = None
    res.fields["severity"] = FieldValue(sev_v, C.start(sev_c).clamp() if sev_v else 0.0, raw_confidence=sev_c)

    img = as_dict(meta.get("image"))
    w = int(img.get("width") or sent_size[0])
    h = int(img.get("height") or sent_size[1])
    se_v, se_c, _ = field_obj(data, "size_estimate_sqft")
    refs = data.get("reference_objects") if isinstance(data.get("reference_objects"), list) else []
    est = S.estimate(data.get("damage_bbox"), refs, w, h, se_v, se_c)
    if no_damage:
        est = S.SizeEstimate(None, None, None, "none", 0.0, "model reports no damage")
    size_c = C.Conf(est.confidence, [est.method])
    C.apply_quality(size_c, quality, low_light)
    res.fields["size_sqft"] = FieldValue(round(est.area_sqft, 2) if est.area_sqft is not None else None,
                                         size_c.clamp() if est.area_sqft is not None else 0.0,
                                         source="derived" if est.method.startswith("reference") else "model",
                                         evidence=est.detail, factors=size_c.factors)
    res.extra.update({
        "size": est.to_dict(),
        "damage_present": not no_damage,
        "damage_bbox": data.get("damage_bbox"),
        "reference_objects": refs,
        "secondary_types": data.get("secondary_types") if isinstance(data.get("secondary_types"), list) else [],
        "material": clean_str(data.get("material")),
        "touches_floor_line": data.get("touches_floor_line") is True,
        "framing_ok": data.get("framing_ok"),
        "notes": clean_str(data.get("notes")),
        "surface_observed": observed,
    })
    return res
