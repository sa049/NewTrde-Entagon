"""Auto-detection of which models a provider account can actually run.

The desk no longer asks the operator to type a model id from memory: it asks the provider's
own `/models` endpoint with the saved key, keeps the chat-capable ids, and marks the one this
codebase recommends. Detection is read-only, bounded (10 s timeout, one retry) and never
leaves the key in a log line.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

from entagon.errors import AppError
from entagon.ml.llm_brain import normalize_provider

OPENAI_MODELS_URL = "https://api.openai.com/v1/models"
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models"
GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"

DETECT_TIMEOUT_SECONDS = 10.0
DETECT_MAX_ATTEMPTS = 2

# ids that list on the account but cannot answer a chat completion
NON_CHAT_MARKERS = (
    "embed",
    "tts",
    "whisper",
    "transcribe",
    "audio",
    "realtime",
    "moderation",
    "dall-e",
    "image",
    "sora",
    "rerank",
    "search",
    "similarity",
    "babbage",
    "davinci",
    "curie",
    "ada-0",
)

# what this codebase would pick first when the account has the id
PREFERRED = {
    "openai": ("gpt-4o-mini", "gpt-4.1-mini", "gpt-4o", "gpt-4.1", "o4-mini", "o3-mini", "gpt-5"),
    "anthropic": (
        "claude-sonnet-4-5",
        "claude-sonnet-4-5-20250929",
        "claude-3-7-sonnet-latest",
        "claude-3-5-haiku-latest",
    ),
    "openrouter": ("google/gemini-2.5-flash", "openai/gpt-4o-mini", "anthropic/claude-sonnet-4.5"),
    "mlai": ("mlai-forge", "gpt-4o-mini"),
    "custom": ("gpt-4o-mini",),
    "gemini": ("gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"),
}


@dataclass(frozen=True)
class DetectedModel:
    id: str
    label: str


@dataclass(frozen=True)
class ModelCatalog:
    provider: str
    models: tuple[DetectedModel, ...]
    recommended: str
    fetched_at: datetime

    def ids(self) -> tuple[str, ...]:
        return tuple(model.id for model in self.models)


def _is_chat_model(model_id: str) -> bool:
    lowered = model_id.lower()
    return not any(marker in lowered for marker in NON_CHAT_MARKERS)


def _ordered(models: list[DetectedModel], provider: str) -> list[DetectedModel]:
    preferred = PREFERRED.get(provider, ())
    by_id = {model.id: model for model in models}
    ranked = [by_id.pop(model_id) for model_id in preferred if model_id in by_id]
    ranked.extend(sorted(by_id.values(), key=lambda model: model.id))
    return ranked


def _endpoint(provider: str, base_url: str | None) -> tuple[str, dict[str, str], str]:
    """Return (url, headers, payload_kind) for the provider's model listing."""
    if provider == "openai":
        return OPENAI_MODELS_URL, {}, "openai"
    if provider == "openrouter":
        return OPENROUTER_MODELS_URL, {}, "openai"
    if provider == "anthropic":
        return ANTHROPIC_MODELS_URL, {"anthropic-version": "2023-06-01"}, "openai"
    if provider in ("mlai", "custom"):
        if not base_url:
            raise AppError(
                "llm_base_url_missing",
                f"Provider '{provider}' needs ENTAGON_LLM_BASE_URL (OpenAI-compatible endpoint) before models can be detected.",
                409,
                {"provider": provider},
            )
        return base_url.rstrip("/") + "/models", {}, "openai"
    if provider in ("gemini", "google"):
        return GEMINI_MODELS_URL, {}, "gemini"
    raise AppError("llm_provider_unsupported", f"Unknown LLM provider '{provider}'.", 422)


def _headers(provider: str, api_key: str, extra: dict[str, str]) -> dict[str, str]:
    if provider == "anthropic":
        return {"x-api-key": api_key, "Content-Type": "application/json", **extra}
    if provider in ("gemini", "google"):
        return {"x-goog-api-key": api_key, "Content-Type": "application/json", **extra}
    return {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", **extra}


def _parse(kind: str, payload: dict) -> list[DetectedModel]:
    if kind == "gemini":
        out = []
        for entry in payload.get("models") or []:
            methods = entry.get("supportedGenerationMethods") or ["generateContent"]
            if "generateContent" not in methods:
                continue
            name = str(entry.get("name") or "").removeprefix("models/")
            if name:
                out.append(DetectedModel(id=name, label=str(entry.get("displayName") or name)))
        return out
    out = []
    for entry in payload.get("data") or payload.get("models") or []:
        model_id = entry.get("id") or entry.get("name")
        if not model_id:
            continue
        label = entry.get("name") if isinstance(entry.get("name"), str) and entry.get("id") else None
        out.append(DetectedModel(id=str(model_id), label=str(label or model_id)))
    return out


def detect_models(
    provider: str,
    api_key: str | None,
    *,
    base_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> ModelCatalog:
    resolved = normalize_provider(provider) or "openai"
    if not api_key:
        raise AppError(
            "llm_key_missing",
            f"No API key for {resolved} yet. Save one below and the desk detects the models for you.",
            409,
            {"provider": resolved},
        )
    url, extra, kind = _endpoint(resolved, base_url)
    last_error: AppError | None = None
    for attempt in range(1, DETECT_MAX_ATTEMPTS + 1):
        try:
            with httpx.Client(timeout=DETECT_TIMEOUT_SECONDS, transport=transport) as client:
                response = client.get(url, headers=_headers(resolved, api_key, extra))
        except httpx.HTTPError as exc:
            last_error = AppError(
                "llm_models_unavailable",
                f"Could not reach {resolved} to list models: {exc.__class__.__name__}.",
                502,
                {"provider": resolved},
            )
            time.sleep(0.5 * attempt + random.uniform(0, 0.2))
            continue
        if response.status_code in (408, 425, 429) or response.status_code >= 500:
            last_error = AppError(
                "llm_models_unavailable",
                f"{resolved} answered {response.status_code} while listing models.",
                502,
                {"provider": resolved},
            )
            if attempt < DETECT_MAX_ATTEMPTS:
                time.sleep(min(2 ** (attempt - 1), 5.0) + random.uniform(0, 0.3))
                continue
            raise last_error
        if response.status_code in (401, 403):
            raise AppError(
                "llm_key_rejected",
                f"{resolved} rejected the saved key ({response.status_code}). Save a working key first.",
                409,
                {"provider": resolved},
            )
        if response.status_code >= 400:
            raise AppError(
                "llm_models_failed",
                f"{resolved} answered {response.status_code}: {response.text[:200]}",
                502,
                {"provider": resolved},
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise AppError(
                "llm_models_failed",
                f"{resolved} returned a response that is not JSON.",
                502,
                {"provider": resolved},
            ) from exc
        found = _ordered([m for m in _parse(kind, payload) if _is_chat_model(m.id)], resolved)
        if not found:
            raise AppError(
                "llm_no_models",
                f"{resolved} lists no chat-capable models for this key.",
                502,
                {"provider": resolved},
            )
        return ModelCatalog(
            provider=resolved,
            models=tuple(found),
            recommended=found[0].id,
            fetched_at=datetime.now(timezone.utc),
        )
    raise last_error or AppError(
        "llm_models_unavailable", f"Could not list models for {resolved}.", 502, {"provider": resolved}
    )
