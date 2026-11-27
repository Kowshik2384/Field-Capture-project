"""Content-addressed response cache.

Key = sha256(endpoint + request options, model, max_tokens, system prompt, user prompt, image bytes).
Lets the eval be re-run for free, and lets a reviewer without an API key replay every number in
the report (FC_CACHE_MODE=replay). Note: image bytes are the JPEG we *send*, re-encoded by Pillow,
so replay assumes the same Pillow major version as when the cache was written.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from .base import ImageInput, ProviderError, ProviderResponse

META_FILE = "_cache_meta.json"


class CachedProvider:
    def __init__(self, inner, cache_dir: Path, mode: str = "readwrite", default_model: str = "",
                 key_extra: str = "", text_model: str = ""):
        if mode not in ("readwrite", "replay", "off"):
            raise ValueError(f"bad cache mode {mode}")
        self.inner = inner
        self.dir = Path(cache_dir)
        self.mode = mode
        self.default_model = default_model or getattr(inner, "model", "")
        self.key_extra = key_extra
        self.text_model = text_model
        self.name = f"cached({getattr(inner, 'name', 'none')})"

    @staticmethod
    def recorded(cache_dir: Path) -> dict:
        """What the cache was recorded with: vision model, text model, endpoint/options key."""
        try:
            return json.loads((Path(cache_dir) / META_FILE).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}

    @staticmethod
    def recorded_model(cache_dir: Path) -> str | None:
        return CachedProvider.recorded(cache_dir).get("model")

    def _key(self, system: str, user: str, images: list[ImageInput] | None, model: str, max_tokens: int) -> str:
        h = hashlib.sha256()
        for part in (self.key_extra, model, str(max_tokens), system, user):
            h.update(part.encode("utf-8"))
            h.update(b"\x00")
        for img in images or []:
            h.update(hashlib.sha256(img.data).digest())
        return h.hexdigest()

    def _write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        try:
            os.replace(tmp, path)
        except PermissionError:      # another thread wrote the same key first (Windows): fine
            os.unlink(tmp)

    def complete(self, *, system: str, user: str, images: list[ImageInput] | None = None,
                 model: str | None = None, max_tokens: int = 1200) -> ProviderResponse:
        model = model or self.default_model
        key = self._key(system, user, images, model, max_tokens)
        path = self.dir / key[:2] / f"{key}.json"
        if self.mode != "off" and path.exists():
            d = json.loads(path.read_text(encoding="utf-8"))
            resp = ProviderResponse(**d)
            resp.cached = True
            return resp
        if self.mode == "replay" or self.inner is None:
            raise ProviderError(f"cache miss in replay mode (model '{model}', key {key[:12]})")
        resp = self.inner.complete(system=system, user=user, images=images, model=model,
                                   max_tokens=max_tokens)
        if self.mode == "readwrite":
            self._write(path, json.dumps(asdict(resp), indent=1))
            if not (self.dir / META_FILE).exists():
                self._write(self.dir / META_FILE, json.dumps(
                    {"model": self.default_model, "text_model": self.text_model or self.default_model,
                     "key_extra": self.key_extra}))
        return resp
