from entagon.models import Balance, Bot, Credential, NewsItem, Position, Trade
from entagon.schemas import BalanceOut, BotOut, CredentialOut, NewsOut, PositionOut, TradeOut


def credential_out(row: Credential) -> CredentialOut:
    return CredentialOut(
        id=row.id,
        platform_id=row.platform_id,
        environment=row.environment,
        label=row.label,
        key_hint=row.key_hint,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def balance_out(row: Balance) -> BalanceOut:
    return BalanceOut(
        platform_id=row.platform_id,
        environment=row.environment,
        currency=row.currency,
        free=float(row.free),
        locked=float(row.locked),
        equity=float(row.equity),
        updated_at=row.updated_at,
    )


def position_out(row: Position) -> PositionOut:
    notional = float(row.entry_price) * float(row.quantity)
    pnl = float(row.unrealized_pnl)
    return PositionOut(
        id=row.id,
        platform_id=row.platform_id,
        environment=row.environment,
        symbol=row.symbol,
        side=row.side,
        quantity=float(row.quantity),
        entry_price=float(row.entry_price),
        mark_price=float(row.mark_price),
        unrealized_pnl=pnl,
        pnl_pct=round(pnl / notional * 100, 4) if notional else 0.0,
        strategy=row.strategy,
        status=row.status,
        external_id=row.external_id,
        opened_at=row.opened_at,
    )


def trade_out(row: Trade) -> TradeOut:
    return TradeOut(
        id=row.id,
        platform_id=row.platform_id,
        environment=row.environment,
        symbol=row.symbol,
        side=row.side,
        quantity=float(row.quantity),
        entry_price=float(row.entry_price),
        exit_price=float(row.exit_price),
        realized_pnl=float(row.realized_pnl),
        fees=float(row.fees),
        strategy=row.strategy,
        external_id=row.external_id,
        opened_at=row.opened_at,
        closed_at=row.closed_at,
    )


def news_out(row: NewsItem) -> NewsOut:
    return NewsOut(
        id=row.id,
        platform_id=row.platform_id,
        source=row.source,
        title=row.title,
        url=row.url,
        summary=row.summary,
        published_at=row.published_at,
    )


def bot_out(row: Bot) -> BotOut:
    return BotOut(
        platform_id=row.platform_id,
        environment=row.environment,
        enabled=row.enabled,
        ai_enabled=row.ai_enabled,
        shadow=row.shadow,
        strategy=row.strategy,
        updated_at=row.updated_at,
    )
