from __future__ import annotations

import dataclasses
import os

from ..config import Settings
from .base import ImageInput, ProviderError, ProviderResponse, VisionProvider
from .cache import CachedProvider
from .openai_compat import OpenAICompatProvider


def resolve_replay_settings(settings: Settings) -> Settings:
    """In replay mode, fill whatever the environment leaves unset (model, text model, endpoint
    options) from what the cache was recorded with, so the documented "no API key?
    FC_CACHE_MODE=replay" path reproduces every cached number without matching env vars by hand."""
    if settings.cache_mode != "replay":
        return settings
    rec = CachedProvider.recorded(settings.cache_dir)
    if not rec:
        return settings
    upd = {}
    if not os.environ.get("FC_MODEL") and rec.get("model"):
        upd["model"] = rec["model"]
    if not os.environ.get("FC_TEXT_MODEL") and not os.environ.get("FC_MODEL") and rec.get("text_model"):
        upd["text_model"] = rec["text_model"]
    return dataclasses.replace(settings, **upd) if upd else settings


def build_provider(settings: Settings):
    """Real provider wrapped in the response cache.

    Replay mode needs no key; if FC_MODEL is unset it uses the model recorded in the cache, so the
    documented "no API key? FC_CACHE_MODE=replay" path works out of the box."""
    inner = None
    model = settings.model
    if settings.cache_mode == "replay" and not model:
        model = CachedProvider.recorded_model(settings.cache_dir) or ""
    if settings.cache_mode != "replay":
        inner = OpenAICompatProvider(
            base_url=settings.base_url, api_key=settings.api_key, model=settings.model,
            json_mode=settings.json_mode, price_input_per_mtok=settings.price_input_per_mtok,
            price_output_per_mtok=settings.price_output_per_mtok, timeout_s=settings.request_timeout_s,
            min_output_tokens=settings.min_output_tokens, max_retries=settings.max_retries,
            image_detail=settings.image_detail, reasoning_effort=settings.reasoning_effort,
        )
    key_extra = f"{settings.base_url}|json={int(settings.json_mode)}|minout={settings.min_output_tokens}"
    # options that change the answer are part of the cache key (only when non-default, so caches
    # recorded before these options existed keep their keys)
    if settings.image_detail != "high":
        key_extra += f"|detail={settings.image_detail or 'omit'}"
    if settings.reasoning_effort:
        key_extra += f"|effort={settings.reasoning_effort}"
    if settings.cache_mode == "replay":
        # replay means "reproduce what was recorded": use the recorded endpoint/options key
        recorded = CachedProvider.recorded(settings.cache_dir).get("key_extra")
        if recorded:
            key_extra = recorded
    return CachedProvider(inner, settings.cache_dir, settings.cache_mode, default_model=model,
                          key_extra=key_extra, text_model=settings.text_model)


__all__ = ["build_provider", "resolve_replay_settings", "ImageInput", "ProviderError", "ProviderResponse", "VisionProvider",
           "CachedProvider", "OpenAICompatProvider"]
