from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text

from entagon.config import get_settings
from entagon.db import get_session_factory
from entagon.models import Platform, User

router = APIRouter(tags=["health"])


@router.get("/healthz")
def healthz():
    return {"status": "ok"}


@router.get("/auth-mode")
def auth_mode():
    """Public: tells the desk whether it must ask for a token."""
    return {"token_required": not get_settings().auth_disabled}


@router.get("/readyz")
def readyz():
    checks = {}
    settings = get_settings()
    from entagon.secretbox import key_available

    checks["encryption_key"] = key_available()
    checks["auth_required"] = not settings.auth_disabled
    try:
        with get_session_factory()() as db:
            db.execute(text("SELECT 1"))
            checks["database"] = True
            checks["platforms"] = db.scalar(select(func.count(Platform.id))) or 0
            checks["users"] = db.scalar(select(func.count(User.id))) or 0
    except Exception as exc:  # noqa: BLE001 - readiness reports, never raises
        checks["database"] = False
        checks["database_error"] = f"{type(exc).__name__}: {exc}"[:200]

    ready = bool(checks.get("database")) and checks["platforms"] > 0
    body = {"status": "ready" if ready else "not_ready", "checks": checks}
    return JSONResponse(body, status_code=200 if ready else 503)
