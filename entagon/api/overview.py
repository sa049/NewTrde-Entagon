from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from entagon.api.serializers import position_out
from entagon.db import get_db
from entagon.deps import get_current_user
from entagon.models import Balance, Bot, Platform, Position, User
from entagon.schemas import Environment, OverviewOut, OverviewPlatform
from entagon.utils import utcnow

router = APIRouter(tags=["overview"])


def build_overview(db: Session, user: User, environment: str | None = None) -> dict:
    platforms = db.scalars(select(Platform).order_by(Platform.sort_order)).all()
    names = {p.id: p for p in platforms}

    balance_statement = select(Balance).where(Balance.user_id == user.id)
    position_statement = select(Position).where(
        Position.user_id == user.id, Position.status == "open"
    )
    if environment:
        balance_statement = balance_statement.where(Balance.environment == environment)
        position_statement = position_statement.where(Position.environment == environment)

    balances = db.scalars(balance_statement).all()
    positions = db.scalars(position_statement.order_by(Position.opened_at.desc())).all()
    bots = {b.platform_id: b for b in db.scalars(select(Bot).where(Bot.user_id == user.id)).all()}

    equity: dict[str, float] = {}
    environments: dict[str, set[str]] = {}
    for row in balances:
        equity[row.platform_id] = equity.get(row.platform_id, 0.0) + float(row.equity)
        environments.setdefault(row.platform_id, set()).add(row.environment)

    open_count: dict[str, int] = {}
    unrealized: dict[str, float] = {}
    for row in positions:
        open_count[row.platform_id] = open_count.get(row.platform_id, 0) + 1
        unrealized[row.platform_id] = unrealized.get(row.platform_id, 0.0) + float(
            row.unrealized_pnl
        )
        environments.setdefault(row.platform_id, set()).add(row.environment)

    items = []
    for platform_id, platform in names.items():
        if platform_id not in equity and platform_id not in open_count:
            continue
        bot = bots.get(platform_id)
        items.append(
            OverviewPlatform(
                platform_id=platform_id,
                name=platform.name,
                kind=platform.kind,
                environments=sorted(environments.get(platform_id, set())),
                equity=round(equity.get(platform_id, 0.0), 8),
                open_positions=open_count.get(platform_id, 0),
                unrealized_pnl=round(unrealized.get(platform_id, 0.0), 8),
                bot_enabled=bool(bot.enabled) if bot else False,
                ai_enabled=bool(bot.ai_enabled) if bot else False,
            )
        )

    total = db.scalar(
        select(func.coalesce(func.sum(Balance.equity), 0)).where(Balance.user_id == user.id)
    )
    return {
        "generated_at": utcnow(),
        "balances_total": round(float(total or 0), 8),
        "open_positions": len(positions),
        "unrealized_pnl": round(sum(float(p.unrealized_pnl) for p in positions), 8),
        "platforms": items,
        "positions": [position_out(row) for row in positions[:50]],
    }


@router.get("/overview", response_model=OverviewOut)
def overview(
    environment: Environment | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return build_overview(db, user, environment)
