from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from entagon.api.serializers import trade_out
from entagon.db import get_db
from entagon.deps import get_current_user, pagination_limit
from entagon.models import Trade, User
from entagon.schemas import Environment, Page, TradeIn, TradeOut
from entagon.services import idempotency
from entagon.services.trading import realized_pnl, require_credential, require_platform
from entagon.utils import decode_cursor, encode_cursor

router = APIRouter(prefix="/trades", tags=["trades"])


@router.get("", response_model=Page[TradeOut])
def list_trades(
    platform_id: str | None = Query(default=None),
    environment: Environment | None = Query(default=None),
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    cursor: str | None = Query(default=None),
    limit: int = Depends(pagination_limit),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    statement = select(Trade).where(Trade.user_id == user.id)
    if platform_id:
        statement = statement.where(Trade.platform_id == platform_id)
    if environment:
        statement = statement.where(Trade.environment == environment)
    if date_from:
        statement = statement.where(Trade.closed_at >= date_from)
    if date_to:
        statement = statement.where(Trade.closed_at <= date_to)
    if cursor:
        ts, row_id = decode_cursor(cursor)
        statement = statement.where(
            or_(Trade.closed_at < ts, and_(Trade.closed_at == ts, Trade.id < row_id))
        )
    rows = db.scalars(
        statement.order_by(Trade.closed_at.desc(), Trade.id.desc()).limit(limit + 1)
    ).all()
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor(rows[-1].closed_at, rows[-1].id)
    return Page[TradeOut](
        items=[trade_out(row) for row in rows], next_cursor=next_cursor, limit=limit
    )


@router.post("", response_model=TradeOut, status_code=201)
def create_trade(
    payload: TradeIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    data = payload.model_dump(mode="json")
    endpoint = "POST /trades"
    replayed = idempotency.replay(db, user, idempotency_key, endpoint, data)
    if replayed is not None:
        return replayed

    require_platform(db, payload.platform_id)
    require_credential(db, user, payload.platform_id, payload.environment)

    pnl = realized_pnl(
        payload.side, payload.quantity, payload.entry_price, payload.exit_price, payload.fees
    )
    row = Trade(
        user_id=user.id,
        platform_id=payload.platform_id,
        environment=payload.environment,
        external_id=payload.external_id,
        symbol=payload.symbol.upper(),
        side=payload.side,
        quantity=Decimal(str(payload.quantity)),
        entry_price=Decimal(str(payload.entry_price)),
        exit_price=Decimal(str(payload.exit_price)),
        realized_pnl=pnl,
        fees=Decimal(str(payload.fees)),
        strategy=payload.strategy,
        opened_at=payload.opened_at,
        closed_at=payload.closed_at,
    )
    db.add(row)
    db.flush()
    body = trade_out(row).model_dump(mode="json")
    idempotency.record(db, user, idempotency_key, endpoint, data, 201, body)
    db.commit()
    return body
