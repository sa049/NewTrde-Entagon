"""Idempotency for POST writes: replay a stored response for the same key + payload."""

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from entagon.errors import AppError
from entagon.models import IdempotencyKey, User


def _payload_hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def replay(
    db: Session, user: User, key: str | None, endpoint: str, payload: dict[str, Any]
) -> dict[str, Any] | None:
    if not key:
        return None
    if len(key) > 128:
        raise AppError("invalid_idempotency_key", "Idempotency-Key must be at most 128 chars.", 400)
    row = db.scalar(
        select(IdempotencyKey).where(IdempotencyKey.user_id == user.id, IdempotencyKey.key == key)
    )
    if row is None:
        return None
    if row.endpoint != endpoint or row.request_hash != _payload_hash(payload):
        raise AppError(
            "idempotency_conflict",
            "This Idempotency-Key was already used with a different request.",
            409,
        )
    return row.response_body


def record(
    db: Session,
    user: User,
    key: str | None,
    endpoint: str,
    payload: dict[str, Any],
    status_code: int,
    body: dict[str, Any],
) -> None:
    if not key:
        return
    db.add(
        IdempotencyKey(
            user_id=user.id,
            key=key,
            endpoint=endpoint,
            request_hash=_payload_hash(payload),
            status_code=status_code,
            response_body=json.loads(json.dumps(body, default=str)),
        )
    )
