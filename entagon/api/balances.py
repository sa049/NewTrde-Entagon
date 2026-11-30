from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from entagon.api.serializers import balance_out
from entagon.db import get_db
from entagon.deps import get_current_user
from entagon.models import Balance, User
from entagon.schemas import BalanceIn, BalanceList, BalanceTotal, Environment
from entagon.services.trading import require_credential, require_platform

router = APIRouter(prefix="/balances", tags=["balances"])


@router.get("", response_model=BalanceList)
def list_balances(
    environment: Environment | None = Query(default=None),
    platform_id: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    statement = select(Balance).where(Balance.user_id == user.id)
    if environment:
        statement = statement.where(Balance.environment == environment)
    if platform_id:
        statement = statement.where(Balance.platform_id == platform_id)
    rows = db.scalars(
        statement.order_by(Balance.platform_id, Balance.environment, Balance.currency)
    ).all()

    totals_statement = select(
        Balance.currency, func.sum(Balance.equity)
    ).where(Balance.user_id == user.id)
    if environment:
        totals_statement = totals_statement.where(Balance.environment == environment)
    if platform_id:
        totals_statement = totals_statement.where(Balance.platform_id == platform_id)
    totals = db.execute(totals_statement.group_by(Balance.currency)).all()

    latest = db.scalar(select(func.max(Balance.updated_at)).where(Balance.user_id == user.id))
    return BalanceList(
        items=[balance_out(row) for row in rows],
        totals=[BalanceTotal(currency=c, equity=float(e)) for c, e in totals],
        updated_at=latest,
    )


@router.put("", response_model=BalanceList)
def sync_balances(
    payload: list[BalanceIn],
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Upsert balance snapshots pushed by a platform adapter or the paper broker."""
    if not payload:
        return BalanceList(items=[], totals=[], updated_at=None)

    seen: set[tuple[str, str, str]] = set()
    for item in payload:
        require_platform(db, item.platform_id)
        require_credential(db, user, item.platform_id, item.environment)
        key = (item.platform_id, item.environment, item.currency)
        if key in seen:
            from entagon.errors import AppError

            raise AppError(
                "duplicate_balance",
                "Each platform/environment/currency may appear once per request.",
                422,
                {"platform_id": item.platform_id, "currency": item.currency},
            )
        seen.add(key)

    for item in payload:
        equity = item.equity if item.equity is not None else item.free + item.locked
        statement = insert(Balance).values(
            user_id=user.id,
            platform_id=item.platform_id,
            environment=item.environment,
            currency=item.currency,
            free=Decimal(str(item.free)),
            locked=Decimal(str(item.locked)),
            equity=Decimal(str(equity)),
            updated_at=func.now(),
        )
        statement = statement.on_conflict_do_update(
            constraint="uq_balances_scope",
            set_={
                "free": statement.excluded.free,
                "locked": statement.excluded.locked,
                "equity": statement.excluded.equity,
                "updated_at": func.now(),
            },
        )
        db.execute(statement)
    db.commit()

    rows = db.scalars(
        select(Balance)
        .where(Balance.user_id == user.id)
        .order_by(Balance.platform_id, Balance.environment, Balance.currency)
    ).all()
    totals_statement = (
        select(Balance.currency, func.sum(Balance.equity))
        .where(Balance.user_id == user.id)
        .group_by(Balance.currency)
    )
    totals = db.execute(totals_statement).all()
    latest = db.scalar(select(func.max(Balance.updated_at)).where(Balance.user_id == user.id))
    return BalanceList(
        items=[balance_out(row) for row in rows],
        totals=[BalanceTotal(currency=c, equity=float(e)) for c, e in totals],
        updated_at=latest,
    )
