import uuid

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from entagon.api.serializers import credential_out
from entagon.db import get_db
from entagon.deps import get_current_user
from entagon.errors import AppError
from entagon.models import Credential, User
from entagon.schemas import (
    CredentialIn,
    CredentialOut,
    CredentialUpdate,
    Environment,
    MessageOut,
)
from entagon.secretbox import encrypt
from entagon.security import mask_key
from entagon.services import idempotency
from entagon.services.trading import require_platform

router = APIRouter(prefix="/credentials", tags=["credentials"])


def _owned(db: Session, user: User, credential_id: uuid.UUID) -> Credential:
    row = db.scalar(
        select(Credential).where(
            Credential.id == credential_id, Credential.user_id == user.id
        )
    )
    if row is None:
        raise AppError("credential_not_found", "Credential not found.", 404)
    return row


@router.get("", response_model=list[CredentialOut])
def list_credentials(
    platform_id: str | None = Query(default=None),
    environment: Environment | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    statement = select(Credential).where(Credential.user_id == user.id)
    if platform_id:
        statement = statement.where(Credential.platform_id == platform_id)
    if environment:
        statement = statement.where(Credential.environment == environment)
    rows = db.scalars(statement.order_by(Credential.platform_id, Credential.environment)).all()
    return [credential_out(row) for row in rows]


@router.post("", response_model=CredentialOut, status_code=201)
def create_credential(
    payload: CredentialIn,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    data = payload.model_dump()
    endpoint = "POST /credentials"
    replayed = idempotency.replay(db, user, idempotency_key, endpoint, data)
    if replayed is not None:
        return replayed

    platform = require_platform(db, payload.platform_id)
    if payload.environment == "testnet" and not platform.supports_testnet:
        raise AppError(
            "environment_not_supported",
            f"{platform.name} has no testnet environment.",
            422,
            {"platform_id": platform.id},
        )
    if payload.environment == "paper" and not platform.supports_paper:
        raise AppError(
            "environment_not_supported",
            f"{platform.name} has no paper environment.",
            422,
            {"platform_id": platform.id},
        )

    api_key = payload.api_key or ""
    api_secret = payload.api_secret or ""
    row = Credential(
        user_id=user.id,
        platform_id=payload.platform_id,
        environment=payload.environment,
        label=payload.label,
        api_key_enc=encrypt(api_key),
        api_secret_enc=encrypt(api_secret),
        key_hint=mask_key(api_key) if api_key else "paper",
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "credential_exists",
            f"A {payload.environment} credential for {payload.platform_id} already exists. "
            "Update or delete it instead.",
            409,
        ) from exc
    body = credential_out(row).model_dump(mode="json")
    idempotency.record(db, user, idempotency_key, endpoint, data, 201, body)
    db.commit()
    return body


@router.get("/{credential_id}", response_model=CredentialOut)
def get_credential(
    credential_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return credential_out(_owned(db, user, credential_id))


@router.patch("/{credential_id}", response_model=CredentialOut)
def update_credential(
    credential_id: uuid.UUID,
    payload: CredentialUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = _owned(db, user, credential_id)
    if payload.label is not None:
        row.label = payload.label
    if payload.api_key is not None:
        row.api_key_enc = encrypt(payload.api_key)
        row.key_hint = mask_key(payload.api_key)
    if payload.api_secret is not None:
        row.api_secret_enc = encrypt(payload.api_secret)
    db.commit()
    db.refresh(row)
    return credential_out(row)


@router.delete("/{credential_id}", response_model=MessageOut)
def delete_credential(
    credential_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = _owned(db, user, credential_id)
    db.delete(row)
    db.commit()
    return MessageOut(status="ok", detail="credential deleted")
