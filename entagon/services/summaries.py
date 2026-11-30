from datetime import datetime

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from entagon.models import Balance, Platform, Trade, User


def build_summary(
    db: Session,
    user: User,
    start: datetime,
    end: datetime,
    granularity: str,
    environment: str | None = None,
) -> dict:
    trade_filters = [Trade.user_id == user.id, Trade.closed_at >= start, Trade.closed_at < end]
    balance_filters = [Balance.user_id == user.id]
    if environment:
        trade_filters.append(Trade.environment == environment)
        balance_filters.append(Balance.environment == environment)

    profit = case((Trade.realized_pnl > 0, Trade.realized_pnl), else_=0)
    loss = case((Trade.realized_pnl < 0, Trade.realized_pnl), else_=0)
    win = case((Trade.realized_pnl > 0, 1), else_=0)

    trade_rows = db.execute(
        select(
            Trade.platform_id,
            Trade.environment,
            func.coalesce(func.sum(profit), 0).label("take_profit"),
            func.coalesce(func.sum(loss), 0).label("stop_loss"),
            func.coalesce(func.sum(Trade.realized_pnl), 0).label("realized_pnl"),
            func.coalesce(func.sum(Trade.fees), 0).label("fees"),
            func.count(Trade.id).label("trades"),
            func.coalesce(func.sum(win), 0).label("wins"),
        )
        .where(*trade_filters)
        .group_by(Trade.platform_id, Trade.environment)
    ).all()

    capital_rows = db.execute(
        select(
            Balance.platform_id,
            Balance.environment,
            func.coalesce(func.sum(Balance.equity), 0).label("capital"),
        )
        .where(*balance_filters)
        .group_by(Balance.platform_id, Balance.environment)
    ).all()

    names = {
        platform.id: platform.name
        for platform in db.scalars(select(Platform)).all()
    }
    rows: dict[tuple[str, str], dict] = {}

    for row in capital_rows:
        key = (row.platform_id, row.environment)
        rows[key] = {
            "platform_id": row.platform_id,
            "platform_name": names.get(row.platform_id, row.platform_id),
            "environment": row.environment,
            "capital": float(row.capital),
            "take_profit": 0.0,
            "stop_loss": 0.0,
            "realized_pnl": 0.0,
            "fees": 0.0,
            "trades": 0,
            "win_rate": 0.0,
        }

    for row in trade_rows:
        key = (row.platform_id, row.environment)
        entry = rows.setdefault(
            key,
            {
                "platform_id": row.platform_id,
                "platform_name": names.get(row.platform_id, row.platform_id),
                "environment": row.environment,
                "capital": 0.0,
                "take_profit": 0.0,
                "stop_loss": 0.0,
                "realized_pnl": 0.0,
                "fees": 0.0,
                "trades": 0,
                "win_rate": 0.0,
            },
        )
        entry["take_profit"] = float(row.take_profit)
        entry["stop_loss"] = float(row.stop_loss)
        entry["realized_pnl"] = float(row.realized_pnl)
        entry["fees"] = float(row.fees)
        entry["trades"] = int(row.trades)
        entry["win_rate"] = round(int(row.wins) / int(row.trades), 4) if row.trades else 0.0

    ordered = sorted(rows.values(), key=lambda r: (r["platform_id"], r["environment"]))
    totals = {
        "capital": round(sum(r["capital"] for r in ordered), 8),
        "take_profit": round(sum(r["take_profit"] for r in ordered), 8),
        "stop_loss": round(sum(r["stop_loss"] for r in ordered), 8),
        "realized_pnl": round(sum(r["realized_pnl"] for r in ordered), 8),
        "fees": round(sum(r["fees"] for r in ordered), 8),
        "trades": sum(r["trades"] for r in ordered),
    }
    return {
        "granularity": granularity,
        "period_start": start,
        "period_end": end,
        "platforms": ordered,
        "totals": totals,
    }
