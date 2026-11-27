"""Shared helpers for extractors."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

from ..providers import ProviderError, ProviderResponse


def norm_conf(x) -> float | None:
    """Model confidences arrive as 0.9, 90, "0.9", "high"... -> float in [0,1] or None."""
    if isinstance(x, bool) or x is None:
        return None
    if isinstance(x, str):
        words = {"very high": 0.95, "high": 0.85, "medium": 0.6, "moderate": 0.6, "low": 0.3, "very low": 0.1}
        if x.strip().lower() in words:
            return words[x.strip().lower()]
        try:
            x = float(x.strip().rstrip("%"))
        except ValueError:
            return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if v != v or v < 0:  # NaN, or -1 = "no confidence available" (DAT Speech convention)
        return None
    if v > 1.0:
        v = v / 100.0
    return max(0.0, min(1.0, v))


def _scalar(v, structured: bool):
    """Keep values the record can hold safely: scalars, or (when allowed) a flat dict of scalars."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if structured and isinstance(v, dict) and all(isinstance(x, (bool, int, float, str, type(None))) for x in v.values()):
        return v
    return json.dumps(v, ensure_ascii=False)[:300]


@dataclass
class FieldValue:
    value: object
    confidence: float
    raw_confidence: float | None = None   # what the model said, normalised, before adjustment
    source: str = "model"                  # model | voice | ocr | derived | rule | printed | decoded_from_serial
    evidence: str | None = None
    factors: list[str] = field(default_factory=list)
    structured: bool = False               # allow a flat dict value (e.g. a measurement)

    def __post_init__(self):
        self.value = _scalar(self.value, self.structured)
        self.raw_confidence = norm_conf(self.raw_confidence)
        self.confidence = round(norm_conf(self.confidence) or 0.0, 3)
        if self.evidence is not None and not isinstance(self.evidence, str):
            self.evidence = json.dumps(self.evidence, ensure_ascii=False)
        if self.evidence is not None:
            self.evidence = self.evidence[:300]
        self.factors = [str(f) for f in (self.factors or [])]

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("structured", None)
        return d


@dataclass
class ExtractionResult:
    capture_type: str
    fields: dict[str, FieldValue]
    extra: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    calls: list[dict] = field(default_factory=list)   # provider usage per call
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "capture_type": self.capture_type,
            "fields": {k: v.to_dict() for k, v in self.fields.items()},
            "extra": self.extra,
            "warnings": self.warnings,
            "calls": self.calls,
            "error": self.error,
        }


def parse_json(text: str) -> dict:
    """Return the first JSON object in a model reply; tolerates code fences and prose around it."""
    t = (text or "").strip()
    dec = json.JSONDecoder()
    try:
        obj = json.loads(t)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    i = t.find("{")
    while i >= 0:
        try:
            obj, _ = dec.raw_decode(t, i)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
        i = t.find("{", i + 1)
    raise ValueError("no JSON object in reply")


def call_json(provider, *, system: str, user: str, images=None, model=None,
              max_tokens: int = 1200) -> tuple[dict, list[dict]]:
    """One call, one retry if the reply isn't a JSON object. Returns (parsed, usage records).
    On failure the raised ProviderError carries .calls so the cost of failed calls is kept."""
    calls: list[dict] = []
    last: Exception | None = None
    for attempt in range(2):
        u = user if attempt == 0 else user + "\n\nYour previous reply was not a valid JSON object. Reply with ONLY the JSON object."
        try:
            resp: ProviderResponse = provider.complete(system=system, user=u, images=images, model=model,
                                                       max_tokens=max_tokens)
        except ProviderError as e:
            e.calls = calls + list(getattr(e, "calls", []) or [])
            raise
        calls.append({"model": resp.model, "input_tokens": resp.input_tokens,
                      "output_tokens": resp.output_tokens, "latency_ms": round(resp.latency_ms, 1),
                      "cost_usd": round(resp.cost_usd, 6), "cached": resp.cached})
        try:
            return parse_json(resp.text), calls
        except ValueError as e:
            last = e
    err = ProviderError(f"model did not return a JSON object: {last}")
    err.calls = calls
    raise err


def field_obj(d: dict | None, key: str) -> tuple[object, object, str | None]:
    """Read {"value":..,"confidence":..,"evidence":..} for key, tolerating a bare value."""
    v = (d or {}).get(key) if isinstance(d, dict) else None
    if isinstance(v, dict) and ("value" in v or "confidence" in v):
        ev = v.get("evidence")
        return v.get("value"), v.get("confidence"), (None if ev is None else str(ev))
    return v, None, None


def clean_str(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, (dict, list)):
        return None
    s = str(v).strip()
    return None if s.lower() in ("", "null", "none", "unknown", "n/a", "illegible") else s


def as_dict(v) -> dict:
    return v if isinstance(v, dict) else {}
