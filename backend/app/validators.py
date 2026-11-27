"""Deterministic checks on extracted fields. These feed confidence, never overwrite values."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from difflib import SequenceMatcher

# Canonical manufacturer names with common spellings seen on plates.
KNOWN_MAKES: dict[str, list[str]] = {
    "A. O. Smith": ["a.o. smith", "ao smith", "a o smith", "a. o. smith"],
    "Bradford White": ["bradford white", "bradford-white"],
    "Rheem": ["rheem"], "Ruud": ["ruud"], "State": ["state water heaters", "state"],
    "American": ["american water heater", "american standard water heater"],
    "Whirlpool": ["whirlpool"], "GE": ["ge", "general electric", "ge appliances"],
    "Kenmore": ["kenmore"], "LG": ["lg", "lg electronics"], "Samsung": ["samsung"],
    "Bosch": ["bosch"], "Frigidaire": ["frigidaire"], "Electrolux": ["electrolux"],
    "Maytag": ["maytag"], "Amana": ["amana"], "KitchenAid": ["kitchenaid", "kitchen aid"],
    "Haier": ["haier"], "Carrier": ["carrier"], "Trane": ["trane"], "Lennox": ["lennox"],
    "Goodman": ["goodman"], "York": ["york"], "Daikin": ["daikin"], "Mitsubishi": ["mitsubishi"],
    "Navien": ["navien"], "Rinnai": ["rinnai"], "Noritz": ["noritz"], "Lochinvar": ["lochinvar"],
    "Panasonic": ["panasonic"], "Sharp": ["sharp"], "Midea": ["midea"], "Hisense": ["hisense"],
    "Godrej": ["godrej"], "Voltas": ["voltas"], "IFB": ["ifb"], "Bajaj": ["bajaj"],
    "Havells": ["havells"], "Crompton": ["crompton"], "V-Guard": ["v-guard", "vguard", "v guard"],
    "Racold": ["racold"], "Philips": ["philips"], "Dyson": ["dyson"], "Black+Decker": ["black+decker", "black & decker", "black and decker"],
}

_ALNUM = re.compile(r"[^A-Z0-9]")


def norm_code(s: str | None) -> str:
    """Normalise model/serial strings for comparison: uppercase alphanumerics only."""
    return _ALNUM.sub("", (s or "").upper())


def canonical_make(raw: str | None) -> tuple[str | None, float]:
    """Return (canonical name, match score 0..1). Unknown brands keep their raw text."""
    if not raw:
        return None, 0.0
    low = raw.strip().lower()
    best, best_score = None, 0.0
    for canon, variants in KNOWN_MAKES.items():
        for v in variants:
            score = 1.0 if low == v else SequenceMatcher(None, low, v).ratio()
            if score > best_score:
                best, best_score = canon, score
    if best_score >= 0.85:
        return best, best_score
    return raw.strip(), best_score


@dataclass
class Check:
    ok: bool
    reason: str


def check_code(value: str | None, kind: str) -> Check:
    v = norm_code(value)
    if not v:
        return Check(False, f"{kind} empty")
    if not (4 <= len(v) <= 25):
        return Check(False, f"{kind} length {len(v)} implausible")
    if not any(c.isdigit() for c in v):
        return Check(False, f"{kind} has no digits")
    return Check(True, f"{kind} format plausible")


_DATE_PATTERNS = [
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})$"), "ymd"),
    (re.compile(r"^(\d{4})-(\d{2})$"), "ym"),
    (re.compile(r"^(\d{4})$"), "y"),
]


def parse_date(value: str | None) -> tuple[int | None, int | None]:
    """Accepts YYYY, YYYY-MM, YYYY-MM-DD (the format the prompt asks for)."""
    if not value:
        return None, None
    v = value.strip()
    for pat, kind in _DATE_PATTERNS:
        m = pat.match(v)
        if m:
            y = int(m.group(1))
            mo = int(m.group(2)) if kind in ("ym", "ymd") else None
            if mo is not None and not 1 <= mo <= 12:
                return y, None
            return y, mo
    return None, None


def check_date(value: str | None, today: dt.date | None = None) -> Check:
    today = today or dt.date.today()
    y, _ = parse_date(value)
    if y is None:
        return Check(False, "date unparseable")
    if not (1960 <= y <= today.year):
        return Check(False, f"year {y} outside 1960..{today.year}")
    return Check(True, "date plausible")


# ----------------------------------------------------------- serial -> date decoders
# Heuristic decoders from public inspector references. They are used only as a
# cross-check on the model's answer; eval/EVAL_REPORT.md reports how often they agree.

_BW_YEAR = "ABCDEFGHJKLMNPSTWXYZ"   # Bradford White: 20-year cycle, skips I, O, Q, R, U, V
_BW_MONTH = "ABCDEFGHJKLM"          # A=Jan ... M=Dec (no I)


def _decode_bradford_white(serial: str, today: dt.date) -> tuple[int, int] | None:
    """Most recent (year, month) not in the future. The letter repeats every 20 years, so the
    year is ambiguous by +-20: use dates_agree() to compare, not ==."""
    s = norm_code(serial)
    if len(s) < 2 or s[0] not in _BW_YEAR or s[1] not in _BW_MONTH:
        return None
    idx = _BW_YEAR.index(s[0])
    month = _BW_MONTH.index(s[1]) + 1
    candidates = [y for y in (1984 + idx, 2004 + idx, 2024 + idx)
                  if (y, month) <= (today.year, today.month)]
    return (max(candidates), month) if candidates else None


CYCLE_YEARS = {"Bradford White": 20}


def dates_agree(make: str | None, decoded_year: int, year: int) -> bool:
    cycle = CYCLE_YEARS.get(make or "")
    return (year - decoded_year) % cycle == 0 if cycle else year == decoded_year


def _decode_ao_smith(serial: str, today: dt.date) -> tuple[int, int] | None:
    """Post-2008 A.O. Smith / State / American: serial starts YYWW (year, week)."""
    s = norm_code(serial)
    if len(s) < 4 or not s[:4].isdigit():
        return None
    yy, ww = int(s[:2]), int(s[2:4])
    if not 1 <= ww <= 53:
        return None
    year = 2000 + yy
    month = min(12, (ww - 1) * 12 // 52 + 1)
    if (year, month) > (today.year, today.month):
        return None
    return year, month


SERIAL_DECODERS = {
    "Bradford White": _decode_bradford_white,
    "A. O. Smith": _decode_ao_smith,
    "State": _decode_ao_smith,
    "American": _decode_ao_smith,
}


def decode_serial_date(make: str | None, serial: str | None,
                       today: dt.date | None = None) -> tuple[int, int] | None:
    if not make or not serial:
        return None
    fn = SERIAL_DECODERS.get(make)
    return fn(serial, today or dt.date.today()) if fn else None


def _tokens(s: str | None) -> list[str]:
    return [t for t in (norm_code(w) for w in re.split(r"[^A-Za-z0-9]+", s or "")) if t]


def text_contains(haystack: str | None, needle: str | None) -> tuple[bool, float]:
    """Is the (normalised) value visible in on-device OCR text? Returns (exact, best fuzzy ratio).

    Short values (< 5 chars, e.g. brand "GE") must equal a whole OCR token or a run of tokens:
    a substring match would let "GE" agree with "VOLTAGE"."""
    h, n = norm_code(haystack), norm_code(needle)
    if not h or not n:
        return False, 0.0
    if len(n) < 5:
        toks = _tokens(haystack)
        joined = {"".join(toks[i:j]) for i in range(len(toks)) for j in range(i + 1, min(len(toks), i + 4) + 1)}
        return (n in joined), (1.0 if n in joined else 0.0)
    if n in h:
        return True, 1.0
    best = 0.0
    L = len(n)
    for i in range(0, max(1, len(h) - L + 1)):
        best = max(best, SequenceMatcher(None, n, h[i:i + L]).ratio())
        if best >= 0.99:
            break
    return False, best
