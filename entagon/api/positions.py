import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from entagon.api.serializers import position_out
from entagon.db import get_db
from entagon.deps import get_current_user, pagination_limit
from entagon.errors import AppError
from entagon.models import Position, User
from entagon.schemas import (
    Environment,
    Page,
    PositionIn,
    PositionOut,
    PositionPatch,
    Side,
)
from entagon.services import idempotency
from entagon.services.trading import require_credential, require_platform, unrealized_pnl
from entagon.utils import decode_cursor, encode_cursor, utcnow

router = APIRouter(prefix="/positions", tags=["positions"])


@router.get("", response_model=Page[PositionOut])
def list_positions(
    status: str | None = Query(default="open"),
    platform_id: str | None = Query(default=None),
    environment: Environment | None = Query(default=None),
    side: Side | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Depends(pagination_limit),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if status is not None and status not in ("open", "closed", "all"):
        raise AppError("invalid_status", "status must be open, closed or all.", 422)
    statement = select(Position).where(Position.user_id == user.id)
    if status and status != "all":
        statement = statement.where(Position.status == status)
    if platform_id:
        statement = statement.where(Position.platform_id == platform_id)
    if environment:
        statement = statement.where(Position.environment == environment)
    if side:
        statement = statement.where(Position.side == side)
    if cursor:
        ts, row_id = decode_cursor(cursor)
        statement = statement.where(
            or_(
                Position.opened_at < ts,
                and_(Position.opened_at == ts, Position.id < row_id),
            )
        )
    rows = db.scalars(
        statement.order_by(Position.opened_at.desc(), Position.id.desc()).limit(limit + 1)
    ).all()
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor(rows[-1].opened_at, rows[-1].id)
    return Page[PositionOut](
        items=[position_out(row) for row in rows], next_cursor=next_cursor, limit=limit
    )


@router.post("", response_model=PositionOut, status_code=201)
def create_position(
    payload: PositionIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    data = payload.model_dump(mode="json")
    endpoint = "POST /positions"
    replayed = idempotency.replay(db, user, idempotency_key, endpoint, data)
    if replayed is not None:
        return replayed

    require_platform(db, payload.platform_id)
    require_credential(db, user, payload.platform_id, payload.environment)

    quantity = Decimal(str(payload.quantity))
    entry = Decimal(str(payload.entry_price))
    mark = Decimal(str(payload.mark_price)) if payload.mark_price else entry
    row = Position(
        user_id=user.id,
        platform_id=payload.platform_id,
        environment=payload.environment,
        external_id=payload.external_id,
        symbol=payload.symbol.upper(),
        side=payload.side,
        quantity=quantity,
        entry_price=entry,
        mark_price=mark,
        unrealized_pnl=unrealized_pnl(payload.side, quantity, entry, mark),
        strategy=payload.strategy,
        status="open",
        opened_at=payload.opened_at or utcnow(),
    )
    db.add(row)
    db.flush()
    body = position_out(row).model_dump(mode="json")
    idempotency.record(db, user, idempotency_key, endpoint, data, 201, body)
    db.commit()
    return body


@router.get("/{position_id}", response_model=PositionOut)
def get_position(
    position_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = db.scalar(
        select(Position).where(Position.id == position_id, Position.user_id == user.id)
    )
    if row is None:
        raise AppError("position_not_found", "Position not found.", 404)
    return position_out(row)


@router.patch("/{position_id}", response_model=PositionOut)
def update_position_mark(
    position_id: uuid.UUID,
    payload: PositionPatch,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = db.scalar(
        select(Position).where(Position.id == position_id, Position.user_id == user.id)
    )
    if row is None:
        raise AppError("position_not_found", "Position not found.", 404)
    if row.status != "open":
        raise AppError("position_closed", "Only open positions can be updated.", 409)
    mark = Decimal(str(payload.mark_price))
    row.mark_price = mark
    if payload.quantity is not None:
        row.quantity = Decimal(str(payload.quantity))
    row.unrealized_pnl = unrealized_pnl(row.side, row.quantity, row.entry_price, mark)
    db.commit()
    db.refresh(row)
    return position_out(row)
