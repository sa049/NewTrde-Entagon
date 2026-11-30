from fastapi import Depends, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from entagon.config import get_settings
from entagon.db import get_db
from entagon.errors import AppError
from entagon.models import User
from entagon.security import hash_token, new_token

_bearer = HTTPBearer(auto_error=False)

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}


def _local_user(db: Session) -> User:
    """The account every request acts as when ENTAGON_AUTH_DISABLED is on."""
    email = get_settings().local_user_email
    user = db.scalar(select(User).where(User.email == email))
    if user is not None:
        return user
    user = User(email=email, display_name="Local operator", token_hash=hash_token(new_token()))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        user = db.scalar(select(User).where(User.email == email))
        if user is None:
            raise
    return user


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> User:
    if get_settings().auth_disabled:
        return _local_user(db)
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AppError(
            "unauthorized", "Missing bearer token.", 401, headers=_UNAUTHORIZED_HEADERS
        )
    user = db.scalar(select(User).where(User.token_hash == hash_token(credentials.credentials)))
    if user is None:
        raise AppError(
            "unauthorized", "Invalid API token.", 401, headers=_UNAUTHORIZED_HEADERS
        )
    return user


def get_user_settings(db: Session, user_id):
    from entagon.models import UserSettings

    settings = db.get(UserSettings, user_id)
    if settings is None:
        settings = UserSettings(user_id=user_id)
        db.add(settings)
        db.flush()
    return settings


def pagination_limit(limit: int = Query(default=50, ge=1, le=100)) -> int:
    return limit
