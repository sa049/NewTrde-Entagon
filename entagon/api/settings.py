import logging

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from entagon.config import get_settings
from entagon.db import get_db
from entagon.deps import get_current_user, get_user_settings
from entagon.errors import AppError
from entagon.ml.llm_brain import DEFAULT_MODEL, normalize_provider
from entagon.ml.model_catalog import detect_models
from entagon.models import User
from entagon.schemas import (
    AIModelCatalogOut,
    AIModelDetectIn,
    AIModelOption,
    SettingsIn,
    SettingsOut,
)
from entagon.secretbox import decrypt, encrypt
from entagon.security import mask_key

logger = logging.getLogger("entagon.settings")

router = APIRouter(prefix="/settings", tags=["settings"])


def _stored_key(settings) -> str | None:
    return decrypt(settings.ai_api_key_enc) if settings.ai_api_key_enc else None


def _out(settings) -> SettingsOut:
    return SettingsOut(
        ai_provider=settings.ai_provider,
        ai_model=settings.ai_model,
        ai_model_source=settings.ai_model_source,
        ai_key_hint=settings.ai_key_hint,
        ai_key_set=bool(settings.ai_api_key_enc),
        updated_at=settings.updated_at,
    )


def _catalog_response(provider: str, api_key: str | None, base_url: str | None) -> AIModelCatalogOut:
    catalog = detect_models(provider, api_key, base_url=base_url)
    return AIModelCatalogOut(
        provider=catalog.provider,
        models=[AIModelOption(id=model.id, label=model.label) for model in catalog.models],
        recommended=catalog.recommended,
        fetched_at=catalog.fetched_at,
    )


@router.get("", response_model=SettingsOut)
def read_settings(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    settings = get_user_settings(db, user.id)
    db.commit()
    db.refresh(settings)
    return _out(settings)


@router.post("/ai/models", response_model=AIModelCatalogOut)
def detect_ai_models(
    payload: AIModelDetectIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List the chat models this provider account can run, without saving anything."""
    settings = get_user_settings(db, user.id)
    provider = normalize_provider(payload.ai_provider or settings.ai_provider)
    api_key = payload.ai_api_key or _stored_key(settings)
    base_url = payload.ai_base_url or get_settings().llm_base_url
    return _catalog_response(provider, api_key, base_url)


@router.put("", response_model=SettingsOut)
def update_settings(
    payload: SettingsIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    settings = get_user_settings(db, user.id)
    requested = normalize_provider(payload.ai_provider) if payload.ai_provider is not None else None
    provider_changed = requested is not None and requested != settings.ai_provider
    if requested is not None:
        settings.ai_provider = requested
    if payload.ai_api_key is not None:
        settings.ai_api_key_enc = encrypt(payload.ai_api_key)
        settings.ai_key_hint = mask_key(payload.ai_api_key)
    if payload.ai_model is not None:
        settings.ai_model = payload.ai_model
        settings.ai_model_source = "manual"
    elif payload.ai_auto_model or provider_changed or settings.ai_model_source == "default":
        settings.ai_model, settings.ai_model_source = _resolve_model(settings)
    db.commit()
    db.refresh(settings)
    return _out(settings)


def _resolve_model(settings) -> tuple[str, str]:
    """Auto-detect the model from the provider account, falling back to the built-in default.

    A failing provider never blocks saving the key itself: the operator still gets a model and
    the reply says where it came from (`ai_model_source`).
    """
    api_key = _stored_key(settings)
    if api_key:
        try:
            catalog = detect_models(settings.ai_provider, api_key, base_url=get_settings().llm_base_url)
        except AppError as exc:
            logger.warning(
                "model_autodetect_failed",
                extra={"event": "model_autodetect_failed", "provider": settings.ai_provider, "code": exc.code},
            )
        else:
            return catalog.recommended, "detected"
    return DEFAULT_MODEL.get(settings.ai_provider, "gpt-4o-mini"), "default"
