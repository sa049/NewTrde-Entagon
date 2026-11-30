import httpx
import pytest

from entagon.api import settings as settings_api
from entagon.errors import AppError
from entagon.ml.model_catalog import ModelCatalog, DetectedModel, detect_models
from datetime import datetime, timezone


def _transport(payload, status=200, calls=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        return httpx.Response(status, json=payload)

    return httpx.MockTransport(handler)


def _catalog(provider="openai", models=("gpt-4o-mini", "gpt-4o")):
    return ModelCatalog(
        provider=provider,
        models=tuple(DetectedModel(id=model, label=model) for model in models),
        recommended=models[0],
        fetched_at=datetime.now(timezone.utc),
    )


def test_detect_keeps_chat_models_and_prefers_recommended():
    payload = {
        "data": [
            {"id": "text-embedding-3-small"},
            {"id": "whisper-1"},
            {"id": "dall-e-3"},
            {"id": "gpt-4o"},
            {"id": "gpt-4o-mini"},
        ]
    }
    catalog = detect_models("openai", "sk-test-key-1234", transport=_transport(payload))
    assert catalog.ids() == ("gpt-4o-mini", "gpt-4o")
    assert catalog.recommended == "gpt-4o-mini"


def test_detect_sends_the_key_as_a_header_and_never_in_the_url():
    calls: list[httpx.Request] = []
    detect_models("openai", "sk-secret-value-1", transport=_transport({"data": [{"id": "gpt-4o"}]}, calls=calls))
    assert calls[0].headers["authorization"] == "Bearer sk-secret-value-1"
    assert "sk-secret-value-1" not in str(calls[0].url)


def test_detect_uses_anthropic_headers():
    calls: list[httpx.Request] = []
    detect_models(
        "anthropic",
        "sk-ant-key-1234",
        transport=_transport({"data": [{"id": "claude-sonnet-4-5"}]}, calls=calls),
    )
    assert calls[0].headers["x-api-key"] == "sk-ant-key-1234"
    assert calls[0].headers["anthropic-version"] == "2023-06-01"


def test_detect_without_key_asks_for_one():
    with pytest.raises(AppError) as info:
        detect_models("openai", None)
    assert info.value.code == "llm_key_missing"
    assert info.value.status_code == 409


def test_rejected_key_is_reported_and_not_retried():
    calls: list[httpx.Request] = []
    with pytest.raises(AppError) as info:
        detect_models("openai", "sk-bad-key-0000", transport=_transport({"error": "bad key"}, status=401, calls=calls))
    assert info.value.code == "llm_key_rejected"
    assert len(calls) == 1


def test_server_error_is_retried_once(monkeypatch):
    monkeypatch.setattr("entagon.ml.model_catalog.time.sleep", lambda *_: None)
    calls: list[httpx.Request] = []
    with pytest.raises(AppError) as info:
        detect_models("openai", "sk-test-key-1234", transport=_transport({"error": "boom"}, status=503, calls=calls))
    assert info.value.code == "llm_models_unavailable"
    assert len(calls) == 2


def test_gemini_payload_is_parsed():
    payload = {
        "models": [
            {"name": "models/gemini-2.5-flash", "displayName": "Gemini 2.5 Flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
        ]
    }
    catalog = detect_models("gemini", "AIza-test-key", transport=_transport(payload))
    assert catalog.ids() == ("gemini-2.5-flash",)


def test_endpoint_lists_models_for_a_stored_key(client, auth, monkeypatch):
    monkeypatch.setattr(settings_api, "detect_models", lambda *a, **k: _catalog())
    saved = client.put("/api/v1/settings", json={"ai_provider": "openai", "ai_model": "gpt-4o"}, headers=auth)
    assert saved.status_code == 200, saved.text
    response = client.post("/api/v1/settings/ai/models", json={"ai_provider": "openai"}, headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["recommended"] == "gpt-4o-mini"
    assert [model["id"] for model in body["models"]] == ["gpt-4o-mini", "gpt-4o"]


def test_endpoint_reports_a_missing_key(client, auth):
    response = client.post("/api/v1/settings/ai/models", json={"ai_provider": "openai"}, headers=auth)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "llm_key_missing"


def test_saving_a_key_without_a_model_auto_detects_it(client, auth, monkeypatch):
    monkeypatch.setattr(settings_api, "detect_models", lambda *a, **k: _catalog(models=("gpt-4o", "gpt-4o-mini")))
    response = client.put(
        "/api/v1/settings",
        json={"ai_provider": "openai", "ai_api_key": "sk-test-key-1234", "ai_auto_model": True},
        headers=auth,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ai_model"] == "gpt-4o"
    assert body["ai_model_source"] == "detected"
    assert body["ai_key_hint"].endswith("1234")
    assert "sk-test-key" not in body["ai_key_hint"]


def test_replacing_the_key_keeps_a_manually_chosen_model(client, auth, monkeypatch):
    monkeypatch.setattr(settings_api, "detect_models", lambda *a, **k: _catalog(models=("gpt-4o",)))
    first = client.put(
        "/api/v1/settings",
        json={"ai_provider": "openai", "ai_api_key": "sk-test-key-1234", "ai_model": "gpt-4.1"},
        headers=auth,
    )
    assert first.json()["ai_model"] == "gpt-4.1"
    second = client.put("/api/v1/settings", json={"ai_api_key": "sk-other-key-5678"}, headers=auth)
    assert second.status_code == 200, second.text
    assert second.json()["ai_model"] == "gpt-4.1"
    assert second.json()["ai_model_source"] == "manual"


def test_switching_provider_redetects_when_no_model_is_given(client, auth, monkeypatch):
    monkeypatch.setattr(
        settings_api,
        "detect_models",
        lambda provider, *_a, **_k: _catalog(provider=provider, models=("claude-sonnet-4-5",)),
    )
    client.put(
        "/api/v1/settings",
        json={"ai_provider": "openai", "ai_api_key": "sk-test-key-1234", "ai_model": "gpt-4o"},
        headers=auth,
    )
    response = client.put("/api/v1/settings", json={"ai_provider": "anthropic"}, headers=auth)
    assert response.status_code == 200, response.text
    assert response.json()["ai_model"] == "claude-sonnet-4-5"
    assert response.json()["ai_model_source"] == "detected"


def test_explicit_model_is_kept_manual(client, auth, monkeypatch):
    monkeypatch.setattr(settings_api, "detect_models", lambda *a, **k: _catalog(models=("gpt-4o",)))
    response = client.put(
        "/api/v1/settings",
        json={"ai_provider": "openai", "ai_api_key": "sk-test-key-1234", "ai_model": "gpt-4.1-mini"},
        headers=auth,
    )
    body = response.json()
    assert body["ai_model"] == "gpt-4.1-mini"
    assert body["ai_model_source"] == "manual"


def test_detection_failure_still_saves_the_key_with_a_default(client, auth, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AppError("llm_models_unavailable", "provider is down", 502)

    monkeypatch.setattr(settings_api, "detect_models", boom)
    response = client.put(
        "/api/v1/settings",
        json={"ai_provider": "openai", "ai_api_key": "sk-test-key-1234"},
        headers=auth,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ai_key_set"] is True
    assert body["ai_model_source"] == "default"
    assert body["ai_model"]


def test_keeping_the_key_alone_does_not_redetect(client, auth, monkeypatch):
    calls = {"n": 0}

    def counted(*_args, **_kwargs):
        calls["n"] += 1
        return _catalog()

    monkeypatch.setattr(settings_api, "detect_models", counted)
    client.put("/api/v1/settings", json={"ai_provider": "openai", "ai_api_key": "sk-test-key-1234"}, headers=auth)
    assert calls["n"] == 1
    response = client.put("/api/v1/settings", json={"ai_provider": "openai"}, headers=auth)
    assert response.status_code == 200
    assert calls["n"] == 1
    assert response.json()["ai_model"] == "gpt-4o-mini"


def test_google_is_saved_as_gemini_with_a_gemini_default(client, auth):
    response = client.put("/api/v1/settings", json={"ai_provider": "google"}, headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ai_provider"] == "gemini"
    assert body["ai_model"] == "gemini-2.5-flash"
