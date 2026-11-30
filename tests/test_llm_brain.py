import json

import httpx
import pytest

from entagon.config import Settings
from entagon.errors import AppError
from entagon.ml import llm_brain
from entagon.ml.llm_brain import LLMBrain, parse_decision

DECISION = {
    "action": "BUY",
    "symbol": "BTC/USDT",
    "sl_price": 66000.0,
    "tp_price": 70000.0,
    "reason": "P(up)=0.74 over 5 bars, stop 1.5 ATR, R:R 2.0.",
}


def _settings(**overrides) -> Settings:
    base = {
        "llm_timeout_seconds": 5.0,
        "llm_max_retries": 1,
        "llm_max_output_tokens": 500,
        "llm_temperature": 0.2,
    }
    base.update(overrides)
    return Settings(**base)


def test_parse_decision_accepts_plain_and_fenced_json():
    decision = parse_decision(json.dumps(DECISION))
    assert decision.action == "BUY"
    fenced = parse_decision("```json\n" + json.dumps(DECISION) + "\n```")
    assert decision.symbol == fenced.symbol == "BTC/USDT"


@pytest.mark.parametrize(
    "text, fragment",
    [
        ("I think you should buy.", "JSON object"),
        ('{"action": "HOLD", "symbol": "BTC/USDT", "sl_price": 1, "tp_price": 2, "reason": "x"}', "schema"),
        ('{"action": "BUY", "symbol": "BTC/USDT", "sl_price": 1, "tp_price": 2}', "schema"),
        (json.dumps({**DECISION, "size": 5}), "schema"),
        ("{not json}", "invalid JSON"),
    ],
)
def test_parse_decision_rejects_bad_replies(text, fragment):
    with pytest.raises(AppError) as exc:
        parse_decision(text)
    assert exc.value.status_code == 502
    assert fragment in exc.value.message


def test_openai_retries_then_succeeds_and_prices_the_call():
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        body = json.loads(request.content)
        assert body["response_format"] == {"type": "json_object"}
        assert body["max_tokens"] == 500
        if attempts["count"] == 1:
            return httpx.Response(429, headers={"retry-after": "0"}, text="slow down")
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(DECISION)}}],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 80},
            },
        )

    brain = LLMBrain(
        provider="openai",
        model="gpt-4o-mini",
        api_key="test-key",
        settings=_settings(),
        transport=httpx.MockTransport(handler),
    )
    decision, result = brain.decide({"symbol": "BTC/USDT", "entry_price": 67000.0})
    assert decision.action == "BUY"
    assert result.attempts == 2
    assert result.prompt_tokens == 1200 and result.completion_tokens == 80
    expected = 1200 / 1_000_000 * 0.15 + 80 / 1_000_000 * 0.60
    assert result.cost_usd == pytest.approx(expected)
    assert result.latency_ms >= 0


def test_gemini_request_uses_response_schema():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        captured["key"] = request.headers.get("x-goog-api-key")
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": json.dumps(DECISION)}]}}],
                "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 70},
            },
        )

    brain = LLMBrain(
        provider="gemini",
        model="gemini-2.5-flash",
        api_key="g-key",
        settings=_settings(),
        transport=httpx.MockTransport(handler),
    )
    decision, result = brain.decide({"symbol": "BTC/USDT"})
    assert decision.action == "BUY"
    assert "gemini-2.5-flash:generateContent" in captured["url"]
    config = captured["body"]["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    assert config["responseSchema"]["required"] == ["action", "symbol", "sl_price", "tp_price", "reason"]
    assert captured["key"] == "g-key"
    assert result.cost_usd > 0


def test_timeout_is_reported_after_retries():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("too slow", request=request)

    brain = LLMBrain(
        provider="openai",
        model="gpt-4o-mini",
        api_key="k",
        settings=_settings(llm_max_retries=0),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(AppError) as exc:
        brain.decide({"symbol": "BTC/USDT"})
    assert exc.value.code == "llm_timeout"


def test_upstream_500_is_surfaced():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    brain = LLMBrain(
        provider="openai",
        model="gpt-4o-mini",
        api_key="k",
        settings=_settings(llm_max_retries=0),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(AppError) as exc:
        brain.decide({"symbol": "BTC/USDT"})
    assert exc.value.code == "llm_upstream_error"


def test_missing_key_is_an_actionable_error(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(AppError) as exc:
        LLMBrain(provider="openai", api_key=None, settings=_settings(llm_api_key=None))
    assert exc.value.code == "llm_key_missing"
    assert "AI bot API key" in exc.value.message


def test_prompt_renders_limits_and_guards_injection():
    prompt = llm_brain.build_system_prompt({"min_risk_reward": 2.0, "min_confidence": 0.65})
    assert "2.0" in prompt and "0.65" in prompt
    assert "untrusted" in prompt
    assert "{min_risk_reward}" not in prompt
    assert llm_brain.PROMPT_VERSION in prompt


def test_prompt_file_is_versioned():
    text = llm_brain.prompt_template()
    assert f"version: {llm_brain.PROMPT_VERSION}" in text
    assert "JSON" in text


def _no_env_keys(monkeypatch):
    for name in llm_brain.PROVIDER_ENV_KEY.values():
        monkeypatch.delenv(name, raising=False)


def test_provider_falls_back_to_whichever_key_is_exported(monkeypatch):
    _no_env_keys(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "g-key")
    brain = LLMBrain(provider="openai", settings=_settings())
    assert brain.provider == "gemini"
    assert brain.model == "gemini-2.5-flash"


def test_a_saved_key_keeps_the_requested_provider(monkeypatch):
    _no_env_keys(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "g-key")
    brain = LLMBrain(provider="openai", api_key="sk-test", settings=_settings())
    assert brain.provider == "openai"


def test_google_is_an_alias_for_gemini(monkeypatch):
    _no_env_keys(monkeypatch)
    brain = LLMBrain(provider="google", api_key="g-key", settings=_settings())
    assert brain.provider == "gemini"
