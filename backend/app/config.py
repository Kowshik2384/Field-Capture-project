"""Runtime configuration, read from environment variables (and backend/.env if present)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
load_dotenv(BACKEND_DIR / ".env")


def _f(name: str, default: float) -> float:
    v = os.environ.get(name, "").strip()
    return float(v) if v else default


def _b(name: str, default: bool) -> bool:
    v = os.environ.get(name, "").strip().lower()
    return default if not v else v in ("1", "true", "yes", "on")


def _opt(name: str, default: str) -> str:
    """Optional string setting: unset -> default; "", "none", "off", "omit" -> "" (don't send)."""
    v = os.environ.get(name)
    if v is None:
        return default
    v = v.strip()
    return "" if v.lower() in ("", "none", "off", "omit") else v


@dataclass(frozen=True)
class Settings:
    # Vision/LLM provider (OpenAI-compatible chat completions: xAI Grok, OpenAI, Gemini compat, ...)
    base_url: str
    api_key: str
    model: str
    text_model: str          # model used for text-only note structuring (can be cheaper)
    json_mode: bool          # send response_format={"type":"json_object"}
    price_input_per_mtok: float
    price_output_per_mtok: float
    request_timeout_s: float
    min_output_tokens: int   # raise for reasoning models that spend output tokens thinking
    image_detail: str        # OpenAI-style image "detail" hint; "" = leave the field out
    reasoning_effort: str    # optional thinking level sent as reasoning_effort; "" = provider default
    max_retries: int         # retries on 429/5xx/network errors (free tiers rate-limit hard)
    # Caching / replay
    cache_mode: str          # "readwrite" | "replay" | "off"
    cache_dir: Path
    # Image preprocessing (cost lever)
    max_image_side: int
    nameplate_roi_crop: bool
    # Storage / API
    data_dir: Path
    api_token: str


def load_settings(**overrides) -> Settings:
    s = dict(
        base_url=os.environ.get("FC_BASE_URL", "https://api.x.ai/v1").rstrip("/"),
        api_key=os.environ.get("FC_API_KEY", ""),
        model=os.environ.get("FC_MODEL", ""),
        text_model=os.environ.get("FC_TEXT_MODEL", "") or os.environ.get("FC_MODEL", ""),
        json_mode=_b("FC_JSON_MODE", True),
        price_input_per_mtok=_f("FC_PRICE_INPUT_PER_MTOK", 0.0),
        price_output_per_mtok=_f("FC_PRICE_OUTPUT_PER_MTOK", 0.0),
        request_timeout_s=_f("FC_REQUEST_TIMEOUT_S", 60.0),
        min_output_tokens=int(_f("FC_MIN_OUTPUT_TOKENS", 0)),
        image_detail=_opt("FC_IMAGE_DETAIL", "high"),
        reasoning_effort=_opt("FC_REASONING_EFFORT", ""),
        max_retries=int(_f("FC_MAX_RETRIES", 2)),
        cache_mode=os.environ.get("FC_CACHE_MODE", "readwrite"),
        cache_dir=Path(os.environ.get("FC_CACHE_DIR", str(REPO_ROOT / "eval" / "cache"))),
        max_image_side=int(_f("FC_MAX_IMAGE_SIDE", 1280)),
        nameplate_roi_crop=_b("FC_NAMEPLATE_ROI_CROP", False),
        data_dir=Path(os.environ.get("FC_DATA_DIR", str(BACKEND_DIR / "data"))),
        api_token=os.environ.get("FC_API_TOKEN", ""),
    )
    s.update(overrides)
    return Settings(**s)
