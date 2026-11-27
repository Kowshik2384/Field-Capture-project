"""OpenAI-compatible provider: request body options, rate-limit waits, token accounting.
No network: httpx.post and time.sleep are replaced."""
from __future__ import annotations

import httpx
import pytest

from app.config import load_settings
from app.providers import build_provider
from app.providers import openai_compat as oc
from app.providers.base import ImageInput


def _reply(usage=None, text='{"ok": true}', status=200, headers=None, body=None):
    req = httpx.Request("POST", "https://example.test/chat/completions")
    if body is not None:
        return httpx.Response(status, text=body, headers=headers or {}, request=req)
    return httpx.Response(status, json={"model": "m", "choices": [{"message": {"content": text},
                                                                    "finish_reason": "stop"}],
                                        "usage": usage or {}}, headers=headers or {}, request=req)


@pytest.fixture
def calls(monkeypatch):
    sent, sleeps, replies = [], [], []
    monkeypatch.setattr(oc.httpx, "post", lambda url, json, timeout, headers: (sent.append(json), replies.pop(0))[1])
    monkeypatch.setattr(oc.time, "sleep", lambda s: sleeps.append(s))
    return sent, sleeps, replies


def _prov(**kw):
    return oc.OpenAICompatProvider(base_url="https://example.test/", api_key="k", model="m", **kw)


IMG = [ImageInput(data=b"\xff\xd8jpeg", mime="image/jpeg")]


def test_default_body_keeps_detail_and_sends_no_reasoning_effort(calls):
    sent, _, replies = calls
    replies.append(_reply())
    _prov().complete(system="s", user="u", images=IMG)
    part = sent[0]["messages"][1]["content"][1]["image_url"]
    assert part["detail"] == "high" and part["url"].startswith("data:image/jpeg;base64,")
    assert "reasoning_effort" not in sent[0]


def test_detail_can_be_left_out_and_reasoning_effort_sent(calls):
    sent, _, replies = calls
    replies.append(_reply())
    _prov(image_detail="", reasoning_effort="low").complete(system="s", user="u", images=IMG)
    assert "detail" not in sent[0]["messages"][1]["content"][1]["image_url"]
    assert sent[0]["reasoning_effort"] == "low"


def test_rate_limit_waits_for_gemini_retry_delay_then_succeeds(calls):
    _, sleeps, replies = calls
    replies += [_reply(status=429, body='{"error": {"details": [{"retryDelay": "17s"}]}}'), _reply()]
    r = _prov().complete(system="s", user="u")
    assert r.text == '{"ok": true}' and sleeps == [17.0]


def test_rate_limit_honours_retry_after_header_and_caps_the_wait(calls):
    _, sleeps, replies = calls
    replies += [_reply(status=429, body="slow down", headers={"Retry-After": "500"}), _reply()]
    _prov().complete(system="s", user="u")
    assert sleeps == [oc.MAX_RATE_LIMIT_WAIT_S]


def test_rate_limit_without_hint_backs_off_exponentially(calls):
    _, sleeps, replies = calls
    replies += [_reply(status=429, body="x"), _reply(status=429, body="x"), _reply()]
    _prov(max_retries=3).complete(system="s", user="u")
    assert sleeps == [2.0, 4.0]


def test_thinking_tokens_missing_from_completion_tokens_are_counted_from_total(calls):
    _, _, replies = calls
    replies.append(_reply(usage={"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1600}))
    r = _prov(price_input_per_mtok=1.0, price_output_per_mtok=10.0).complete(system="s", user="u")
    assert (r.input_tokens, r.output_tokens) == (1000, 600)
    assert r.cost_usd == pytest.approx(1000 / 1e6 * 1.0 + 600 / 1e6 * 10.0)


def test_reasoning_already_inside_completion_tokens_is_not_double_counted(calls):
    _, _, replies = calls
    replies.append(_reply(usage={"prompt_tokens": 1000, "completion_tokens": 600, "total_tokens": 1600,
                                 "completion_tokens_details": {"reasoning_tokens": 500}}))
    assert _prov().complete(system="s", user="u").output_tokens == 600


def test_new_options_change_the_cache_key_only_when_not_default(tmp_path, monkeypatch):
    base = dict(cache_mode="off", model="m", cache_dir=tmp_path)
    default = build_provider(load_settings(**base)).key_extra
    assert "detail" not in default and "effort" not in default
    assert build_provider(load_settings(**base, image_detail="")).key_extra.endswith("|detail=omit")
    assert build_provider(load_settings(**base, reasoning_effort="low")).key_extra.endswith("|effort=low")


def test_env_values_none_and_empty_mean_leave_out(monkeypatch):
    monkeypatch.setenv("FC_IMAGE_DETAIL", "none")
    monkeypatch.setenv("FC_REASONING_EFFORT", "")
    s = load_settings()
    assert s.image_detail == "" and s.reasoning_effort == ""
    monkeypatch.delenv("FC_IMAGE_DETAIL")
    assert load_settings().image_detail == "high"
