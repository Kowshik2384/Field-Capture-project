"""note: [free text] -> structured fields. Text-only call (cheap)."""
from __future__ import annotations

import datetime as dt

from .. import confidence as C
from .common import ExtractionResult, FieldValue, as_dict, call_json, clean_str, norm_conf

PROMPT_VERSION = "note-v1"

SYSTEM = """You structure short spoken field notes from a property-damage technician.
The text came from speech recognition and may contain recognition errors. Do not invent facts.
Reply with ONE JSON object and nothing else."""

USER_TMPL = """Note: "{text}"
Context: current room is {room}.

Return JSON (each field {{"value": ..., "confidence": 0-1}}):
{{
  "category": "observation"|"measurement"|"hazard"|"customer_statement"|"follow_up"|"other",
  "component": short noun phrase for the building element (e.g. "subfloor", "drain line") or null,
  "condition": short phrase (e.g. "soft", "leaking", "musty odor") or null,
  "location": where, as said (e.g. "by the cabinet") or null,
  "room": room if the note names one, else null,
  "suspected_cause": or null,
  "measurement": {{"value": {{"quantity": number, "unit": str}} or null, "confidence": 0-1}},
  "severity": "low"|"medium"|"high"|null,
  "action_required": true|false,
  "likely_asr_error": {{"value": true|false, "confidence": 0-1}}
}}"""

FIELDS = ["category", "component", "condition", "location", "room", "suspected_cause",
          "measurement", "severity", "action_required", "likely_asr_error"]


def extract_note(provider, image: bytes | None, meta: dict, settings, today: dt.date | None = None,
                 thresholds: dict | None = None) -> ExtractionResult:
    text = (meta.get("note_text") or "").strip()
    res = ExtractionResult("note", {}, extra={"prompt_version": PROMPT_VERSION, "text": text})
    if not text:
        res.error = "empty note"
        return res
    ctx_room = as_dict(meta.get("context")).get("current_room") or "unknown"
    data, calls = call_json(provider, system=SYSTEM, user=USER_TMPL.format(text=text, room=ctx_room),
                            model=settings.text_model or None, max_tokens=600)
    res.calls = calls
    asr_conf = norm_conf(as_dict(meta.get("command")).get("asr_confidence"))
    asr_flag = as_dict(data.get("likely_asr_error"))
    for f in FIELDS:
        v = data.get(f)
        if isinstance(v, dict) and ("value" in v or "confidence" in v):
            val, conf = v.get("value"), v.get("confidence")
        else:
            val, conf = v, None
        structured = f == "measurement"
        if f == "action_required" or f == "likely_asr_error":
            val = val if isinstance(val, bool) else None
        elif structured:
            val = val if isinstance(val, dict) and val else None
        else:
            val = clean_str(val)          # strings only: rooms/components go into sets and keys
        c = C.start(conf if conf is not None else (0.8 if val is not None else 0.0))
        if asr_conf is not None and asr_conf < 0.6:
            c.mul(0.8, f"low ASR confidence {asr_conf:.2f}")
        if asr_flag.get("value") is True and f != "likely_asr_error":
            c.mul(0.8, "model suspects a speech-recognition error")
        res.fields[f] = FieldValue(val, c.clamp() if val is not None else 0.0, raw_confidence=conf,
                                   factors=c.factors, structured=structured)
    if res.fields["room"].value is None and ctx_room != "unknown":
        res.fields["room"] = FieldValue(str(ctx_room), 0.6, source="derived",
                                        evidence="room of the previous capture")
    res.fields["text"] = FieldValue(text, 1.0 if asr_conf is None else asr_conf, source="voice")
    return res
