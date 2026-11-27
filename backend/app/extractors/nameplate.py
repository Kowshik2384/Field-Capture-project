"""capture nameplate -> make, model, serial number, manufacture date (+ appliance type)."""
from __future__ import annotations

import datetime as dt

from .. import confidence as C
from .. import validators as V
from ..imaging import ocr_roi, prepare_jpeg
from ..providers import ImageInput
from .common import ExtractionResult, FieldValue, as_dict, call_json, clean_str, field_obj

PROMPT_VERSION = "nameplate-v1"

SYSTEM = """You read equipment data plates (nameplates / rating labels) for a property-damage field technician.
Transcribe exactly what is printed. Never guess or fill in plausible values: if a field is not readable, return null.
Reply with ONE JSON object and nothing else."""

USER = """This photo was taken hands-free from smart glasses. Extract the appliance nameplate fields.

Return JSON:
{
  "is_nameplate": true|false,
  "appliance_type": "water_heater"|"furnace"|"air_conditioner"|"boiler"|"refrigerator"|"washer"|"dryer"|"dishwasher"|"microwave"|"oven"|"other"|null,
  "make":   {"value": str|null, "confidence": 0-1, "evidence": "exact text you read"},
  "model":  {"value": str|null, "confidence": 0-1, "evidence": "..."},
  "serial": {"value": str|null, "confidence": 0-1, "evidence": "..."},
  "manufacture_date": {"value": "YYYY-MM-DD"|"YYYY-MM"|"YYYY"|null, "confidence": 0-1,
                       "source": "printed"|"decoded_from_serial"|null, "evidence": "..."},
  "legibility": "good"|"partial"|"poor",
  "other": {"capacity": str|null, "voltage": str|null, "fuel": str|null}
}
Rules:
- "model" and "serial" are the values printed next to labels such as MODEL / MOD / M/N and SERIAL / SER / S/N. Copy characters exactly; do not add or drop characters.
- make = the brand/manufacturer name.
- manufacture_date: use a printed date (MFG DATE, DATE, MFD) if present; otherwise decode from the serial only if you know that brand's convention, and set source "decoded_from_serial".
- confidence = probability your value is exactly right. Use < 0.5 when characters are blurred, dark, cut off or ambiguous (0/O, 1/I, 5/S, 8/B)."""


def extract_nameplate(provider, image: bytes, meta: dict, settings, today: dt.date | None = None,
                      thresholds: dict | None = None) -> ExtractionResult:
    today = today or dt.date.today()
    ocr = meta.get("ocr") or {}
    crop = None
    if settings.nameplate_roi_crop and ocr.get("blocks") and meta.get("image"):
        crop = ocr_roi(ocr["blocks"], meta["image"]["width"], meta["image"]["height"])
    jpeg, sent_size = prepare_jpeg(image, settings.max_image_side, crop)

    data, calls = call_json(provider, system=SYSTEM, user=USER, images=[ImageInput(jpeg)])
    res = ExtractionResult("nameplate", {}, calls=calls,
                           extra={"prompt_version": PROMPT_VERSION, "sent_image_size": list(sent_size),
                                  "roi_crop": list(crop) if crop else None})
    legibility = str(data.get("legibility") or "partial").strip().lower()
    leg_k = C.LEGIBILITY.get(legibility, 0.85)
    not_plate = data.get("is_nameplate") is False
    quality = meta.get("quality")
    low_light = (thresholds or {}).get("dark_mean_luma_min", 45.0) * 1.5
    ocr_text = str(ocr.get("text") or "")

    def finish(name: str, value, raw_conf, evidence, check: V.Check | None, ocr_check: bool,
               near_is_disagreement: bool) -> None:
        c = C.start(raw_conf)
        if value is None:
            # No value: nothing to be confident about.
            res.fields[name] = FieldValue(None, 0.0, raw_confidence=raw_conf, evidence=evidence,
                                          factors=["no value returned"])
            return
        if leg_k != 1.0:
            c.mul(leg_k, f"legibility {legibility}")
        if not_plate:
            c.mul(C.NOT_A_NAMEPLATE, "model says this is not a nameplate")
        if check is not None and not check.ok:
            c.mul(C.VALIDATOR_FAIL, check.reason)
        if ocr_check and ocr_text.strip():
            exact, ratio = V.text_contains(ocr_text, str(value))
            if exact:
                c.boost(C.OCR_MATCH_BOOST, "on-device OCR read the same string")
            elif ratio >= 0.8 and near_is_disagreement:
                # For codes, "almost the same" means the two readers disagree on characters.
                c.mul(C.OCR_NEAR_DISAGREE, f"on-device OCR differs by a few characters ({ratio:.2f})")
            elif ratio < 0.8:
                c.mul(C.OCR_MISS, "not found in on-device OCR text")
        C.apply_quality(c, quality, low_light)
        res.fields[name] = FieldValue(value, c.clamp(), raw_confidence=raw_conf, evidence=evidence,
                                      factors=c.factors)

    if not_plate:
        res.warnings.append("model says this is not a nameplate")

    raw_make, mc, me = field_obj(data, "make")
    raw_make = clean_str(raw_make)
    make, score = V.canonical_make(raw_make)
    finish("make", make, mc, me, None, ocr_check=True, near_is_disagreement=False)
    if make and score < 0.85:
        f = res.fields["make"]
        f.factors.append("x0.9 brand not in known list")
        f.confidence = round(f.confidence * 0.9, 3)

    model, moc, moe = field_obj(data, "model")
    model = clean_str(model)
    finish("model", model, moc, moe, V.check_code(model, "model") if model else None,
           ocr_check=True, near_is_disagreement=True)

    serial, sc, se = field_obj(data, "serial")
    serial = clean_str(serial)
    finish("serial", serial, sc, se, V.check_code(serial, "serial") if serial else None,
           ocr_check=True, near_is_disagreement=True)

    date_val, dc, de = field_obj(data, "manufacture_date")
    date_val = clean_str(date_val)
    d_src = as_dict(data.get("manufacture_date")).get("source")
    finish("manufacture_date", date_val, dc, de, V.check_date(date_val, today) if date_val else None,
           ocr_check=False, near_is_disagreement=False)
    serial_conf = res.fields["serial"].confidence
    decoded = V.decode_serial_date(make, serial, today)
    if date_val:
        f = res.fields["manufacture_date"]
        f.source = d_src if d_src in ("printed", "decoded_from_serial") else "model"
        y, _m = V.parse_date(date_val)
        cc = C.Conf(f.confidence, f.factors)
        if f.source == "decoded_from_serial" and cc.value > serial_conf:
            # A date decoded from the serial can't be more right than the serial reading itself.
            cc.value = serial_conf
            cc.factors.append(f"capped at serial confidence {serial_conf:.2f} (decoded from it)")
        if decoded and y is not None:
            if not V.dates_agree(make, decoded[0], y):
                cc.mul(C.DECODER_DISAGREE, f"serial decoder says {decoded[0]}-{decoded[1]:02d}")
            elif f.source == "printed":
                # Printed date and serial code are independent evidence that agree.
                cc.floor(C.DECODER_AGREE_FLOOR, f"printed date matches serial code ({decoded[0]}-{decoded[1]:02d})")
        f.confidence = cc.clamp()
    elif decoded:
        # Model gave no date; fall back to our own decoder, at modest confidence.
        res.fields["manufacture_date"] = FieldValue(
            f"{decoded[0]}-{decoded[1]:02d}", round(0.55 * serial_conf, 3),
            source="derived", evidence=f"decoded from serial with {make} convention",
            factors=["decoder only; 0.55 x serial confidence"])

    at = clean_str(data.get("appliance_type"))
    at_conf = (0.8 * leg_k) * (C.NOT_A_NAMEPLATE if not_plate else 1.0)
    res.fields["appliance_type"] = FieldValue(at, at_conf if at else 0.0, source="model")
    res.extra["other"] = as_dict(data.get("other"))
    res.extra["legibility"] = legibility
    return res
