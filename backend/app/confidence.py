"""Field confidence = the model's own score, adjusted by evidence we can check.

LLM self-reported confidence is poorly calibrated (it says 0.95 for a misread serial). So each
field starts from the model's number and is pushed up or down by independent signals:
  * validator checks (format, plausibility)
  * agreement with on-device OCR text (ML Kit ran on the phone, a separate reader)
  * frame quality (frame accepted despite failing a check, low light)
  * model-reported legibility
Every adjustment is recorded in `factors`, so the job record shows *why* a field is 0.42.
The eval reports whether this actually helps (calibration table + AUROC, raw vs adjusted).
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Conf:
    value: float
    factors: list[str] = field(default_factory=list)

    def mul(self, k: float, why: str) -> "Conf":
        self.value *= k
        self.factors.append(f"x{k:g} {why}")
        return self

    def boost(self, frac: float, why: str) -> "Conf":
        """Move a fraction of the way towards 1."""
        self.value = self.value + (1 - self.value) * frac
        self.factors.append(f"+{frac:g} toward 1: {why}")
        return self

    def floor(self, v: float, why: str) -> "Conf":
        if self.value < v:
            self.value = v
            self.factors.append(f"floor {v:g}: {why}")
        return self

    def clamp(self) -> float:
        self.value = max(0.01, min(0.99, self.value))
        return round(self.value, 3)


def start(model_conf) -> Conf:
    """Model score as a float in [0,1]. Unparseable/missing -> 0.5, flagged as such."""
    from .extractors.common import norm_conf
    c = norm_conf(model_conf)
    if c is None:
        return Conf(0.5, ["model gave no usable confidence; start 0.5"])
    return Conf(c, [f"model {c:.2f}"])


# Multipliers are deliberately few and round; eval/tune_confidence results are in the report.
VALIDATOR_FAIL = 0.4
OCR_MATCH_BOOST = 0.5
OCR_NEAR_DISAGREE = 0.7   # OCR read almost the same code: the two readers DISAGREE on characters
OCR_MISS = 0.75
NOT_A_NAMEPLATE = 0.5
COERCED_VALUE = 0.5       # model answered outside the allowed set / contradicted itself
QUALITY_FLAG = 0.8
LOW_LIGHT = 0.9
LEGIBILITY = {"good": 1.0, "partial": 0.85, "poor": 0.6}
DECODER_AGREE_FLOOR = 0.85
DECODER_DISAGREE = 0.5


def apply_quality(c: Conf, quality: dict | None, low_light_luma: float) -> Conf:
    if not quality:
        return c
    for reason in quality.get("flagged_reasons") or []:
        c.mul(QUALITY_FLAG, f"frame accepted with '{reason}'")
    mean = (quality.get("metrics") or {}).get("mean_luma")
    if mean is not None and mean < low_light_luma:
        c.mul(LOW_LIGHT, f"low light (mean luma {mean:.0f})")
    return c
