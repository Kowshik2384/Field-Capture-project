"""Provider interface: one call = one prompt (+ optional images) -> JSON text + usage."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class ImageInput:
    data: bytes            # JPEG bytes, already preprocessed
    mime: str = "image/jpeg"


@dataclass
class ProviderResponse:
    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    cached: bool = False
    raw: dict = field(default_factory=dict)


class ProviderError(RuntimeError):
    pass


class VisionProvider(Protocol):
    name: str

    def complete(
        self, *, system: str, user: str, images: list[ImageInput] | None = None,
        model: str | None = None, max_tokens: int = 1200,
    ) -> ProviderResponse: ...
