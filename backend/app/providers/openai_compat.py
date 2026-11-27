"""OpenAI-compatible chat-completions provider.

Works with any endpoint that speaks POST {base_url}/chat/completions with image_url content
parts: xAI (Grok, base_url https://api.x.ai/v1), OpenAI, Gemini's OpenAI-compatible endpoint,
OpenRouter, a local vLLM/Ollama server, ...
"""
from __future__ import annotations

import base64
import re
import time

import httpx

from .base import ImageInput, ProviderError, ProviderResponse

MAX_RATE_LIMIT_WAIT_S = 60.0


def _retry_after_s(r: httpx.Response, attempt: int) -> float:
    """How long to wait before retrying a 429/5xx: the server's Retry-After header, else Gemini's
    `"retryDelay": "17s"` in the error body, else exponential backoff (2, 4, 8, ... s)."""
    wait = None
    ra = r.headers.get("retry-after", "").strip()
    if ra:
        try:
            wait = float(ra)
        except ValueError:
            pass
    if wait is None:
        m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', r.text or "")
        if m:
            wait = float(m.group(1))
    if wait is None:
        wait = 2.0 * (2 ** attempt)
    return max(0.5, min(wait, MAX_RATE_LIMIT_WAIT_S))


class OpenAICompatProvider:
    name = "openai_compat"

    def __init__(self, *, base_url: str, api_key: str, model: str, json_mode: bool = True,
                 price_input_per_mtok: float = 0.0, price_output_per_mtok: float = 0.0,
                 timeout_s: float = 60.0, max_retries: int = 2, min_output_tokens: int = 0,
                 image_detail: str = "high", reasoning_effort: str = ""):
        if not model:
            raise ProviderError("FC_MODEL is not set (see backend/.env.example)")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.json_mode = json_mode
        self.pin = price_input_per_mtok
        self.pout = price_output_per_mtok
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        # Reasoning models (e.g. Grok 4, Gemini 3) spend output tokens thinking before they answer; a
        # small cap returns an empty or cut-off reply. FC_MIN_OUTPUT_TOKENS raises every call's cap.
        self.min_output_tokens = min_output_tokens
        # OpenAI/xAI image "detail" hint; "" leaves the field out for endpoints that reject it.
        self.image_detail = image_detail
        # Optional thinking level (e.g. "low", "minimal"); "" sends nothing (provider default).
        self.reasoning_effort = reasoning_effort

    def complete(self, *, system: str, user: str, images: list[ImageInput] | None = None,
                 model: str | None = None, max_tokens: int = 1200) -> ProviderResponse:
        if not self.api_key:
            raise ProviderError("FC_API_KEY is not set and the response is not in the cache")
        content: list[dict] = [{"type": "text", "text": user}]
        for img in images or []:
            b64 = base64.b64encode(img.data).decode("ascii")
            image_url = {"url": f"data:{img.mime};base64,{b64}"}
            if self.image_detail:
                image_url["detail"] = self.image_detail
            content.append({"type": "image_url", "image_url": image_url})
        body: dict = {
            "model": model or self.model,
            "temperature": 0,
            "max_tokens": max(max_tokens, self.min_output_tokens),
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": content}],
        }
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort

        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            t0 = time.perf_counter()
            try:
                r = httpx.post(f"{self.base_url}/chat/completions", json=body, timeout=self.timeout_s,
                               headers={"Authorization": f"Bearer {self.api_key}"})
                latency = (time.perf_counter() - t0) * 1000
                if r.status_code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                    # free tiers (e.g. Gemini) allow only a few requests per minute: wait as told
                    time.sleep(_retry_after_s(r, attempt))
                    continue
                if r.status_code >= 400:
                    raise ProviderError(f"HTTP {r.status_code}: {r.text[:400]}")
                try:
                    data = r.json()
                    choice = data["choices"][0]
                    content = choice["message"].get("content")
                except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
                    raise ProviderError(f"unexpected provider reply ({type(e).__name__}): {r.text[:300]}")
                if isinstance(content, list):   # some providers return content parts
                    content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
                text = content if isinstance(content, str) else ""
                usage = data.get("usage") or {}
                tin = int(usage.get("prompt_tokens") or 0)
                tout = int(usage.get("completion_tokens") or 0)
                reasoning = int(((usage.get("completion_tokens_details") or {}).get("reasoning_tokens")) or 0)
                total = int(usage.get("total_tokens") or 0)
                if total > tin + tout:          # thinking billed as output but left out of completion_tokens
                    tout = total - tin
                elif reasoning > tout:          # reported separately rather than included
                    tout += reasoning
                cost = tin / 1e6 * self.pin + tout / 1e6 * self.pout
                if not text.strip():
                    err = ProviderError(f"empty reply (finish_reason={choice.get('finish_reason')}); "
                                        "for reasoning models raise FC_MIN_OUTPUT_TOKENS")
                    err.calls = [{"model": data.get("model", body["model"]), "input_tokens": tin,
                                  "output_tokens": tout, "latency_ms": round(latency, 1),
                                  "cost_usd": round(cost, 6), "cached": False}]
                    raise err
                return ProviderResponse(text=text, model=data.get("model", body["model"]),
                                        input_tokens=tin, output_tokens=tout, latency_ms=latency,
                                        cost_usd=cost, raw={"usage": usage,
                                                            "finish_reason": choice.get("finish_reason")})
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last_err = e
                if attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
        raise ProviderError(f"provider unreachable: {last_err}")
