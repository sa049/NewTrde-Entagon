"""Clearly-labelled demo dataset for trying the menus without a live account.

Every row this module creates is tagged: news rows use the source "Entagon Demo",
trades/positions use external ids starting with "demo-", credentials are labelled
"Demo paper". Run `entagon db seed --demo --email you@example.com` to load it.
"""

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from entagon.models import Balance, Credential, NewsItem, Platform, Position, Trade, User
from entagon.secretbox import encrypt
from entagon.services.trading import unrealized_pnl
from entagon.utils import utcnow


def seed_demo(db: Session, user: User) -> str:
    existing = db.scalar(
        select(Trade.id).where(Trade.user_id == user.id, Trade.external_id.startswith("demo-"))
    )
    if existing is not None:
        return "demo data already present, nothing to do"

    platforms = {p.id: p for p in db.scalars(select(Platform)).all()}
    now = utcnow()

    for platform_id, equity in (("binance", 10000), ("bybit", 4200), ("exness", 5000)):
        if platform_id not in platforms:
            continue
        db.add(
            Credential(
                user_id=user.id,
                platform_id=platform_id,
                environment="paper",
                label="Demo paper",
                api_key_enc=encrypt(""),
                api_secret_enc=encrypt(""),
                key_hint="paper",
            )
        )
        db.add(
            Balance(
                user_id=user.id,
                platform_id=platform_id,
                environment="paper",
                currency="USD" if platforms[platform_id].kind == "forex" else "USDT",
                free=Decimal(equity),
                locked=Decimal("0"),
                equity=Decimal(equity),
            )
        )

    open_positions = [
        ("binance", "BTCUSDT", "long", "0.05", "62000", "64150", "momentum"),
        ("bybit", "ETHUSDT", "short", "1.5", "3200", "3125", "breakout"),
        ("exness", "XAUUSD", "long", "2", "2380.5", "2396.2", "ai_discretionary"),
    ]
    for index, (platform_id, symbol, side, qty, entry, mark, strategy) in enumerate(open_positions):
        quantity = Decimal(qty)
        entry_price = Decimal(entry)
        mark_price = Decimal(mark)
        db.add(
            Position(
                user_id=user.id,
                platform_id=platform_id,
                environment="paper",
                external_id=f"demo-open-{index + 1}",
                symbol=symbol,
                side=side,
                quantity=quantity,
                entry_price=entry_price,
                mark_price=mark_price,
                unrealized_pnl=unrealized_pnl(side, quantity, entry_price, mark_price),
                strategy=strategy,
                status="open",
                opened_at=now - timedelta(hours=6 + index),
            )
        )

    closed = [
        ("binance", "BTCUSDT", "long", "0.02", "61200", "62150", "4.5", "momentum", 0),
        ("binance", "SOLUSDT", "long", "20", "142.5", "139.8", "2.0", "breakout", 2),
        ("binance", "BTCUSDT", "short", "0.01", "63500", "63120", "1.2", "ai_discretionary", 4),
        ("bybit", "ETHUSDT", "long", "1", "3050", "3098", "1.0", "momentum", 6),
        ("exness", "XAUUSD", "long", "1", "2362.0", "2378.4", "0.5", "ai_discretionary", 8),
        ("exness", "EURUSD", "short", "0.5", "1.0890", "1.0862", "0.4", "mean_reversion", 12),
        ("binance", "ETHUSDT", "long", "2", "3110", "3062", "1.6", "breakout", 20),
        ("bybit", "BTCUSDT", "long", "0.01", "59800", "60950", "0.8", "momentum", 33),
    ]
    for index, (
        platform_id,
        symbol,
        side,
        qty,
        entry,
        exit_price,
        fees,
        strategy,
        days_ago,
    ) in enumerate(closed):
        quantity = Decimal(qty)
        entry_price = Decimal(entry)
        exit_value = Decimal(exit_price)
        direction = 1 if side == "long" else -1
        pnl = (exit_value - entry_price) * quantity * direction - Decimal(fees)
        opened = now - timedelta(days=days_ago, hours=6)
        db.add(
            Trade(
                user_id=user.id,
                platform_id=platform_id,
                environment="paper",
                external_id=f"demo-closed-{index + 1}",
                symbol=symbol,
                side=side,
                quantity=quantity,
                entry_price=entry_price,
                exit_price=exit_value,
                realized_pnl=pnl.quantize(Decimal("0.01")),
                fees=Decimal(fees),
                strategy=strategy,
                opened_at=opened,
                closed_at=opened + timedelta(hours=4),
            )
        )

    demo_news = [
        ("Binance lists new spot pair", "binance", "Binance will open trading for a new spot pair."),
        ("Bitcoin ETF inflows continue", None, "Spot ETF products recorded another week of inflows."),
        ("Gold holds near highs before US data", None, "XAU/USD trades in a tight range ahead of CPI."),
    ]
    for index, (title, platform_id, summary) in enumerate(demo_news):
        db.add(
            NewsItem(
                platform_id=platform_id,
                source="Entagon Demo",
                title=title,
                url=f"https://example.invalid/entagon-demo/{index + 1}",
                summary=summary,
                published_at=now - timedelta(hours=index * 5 + 1),
            )
        )

    db.commit()
    return "demo data created (paper accounts, demo trades, demo news)"


def seed_demo_summary() -> str:
    return "run with --demo and a user email to load the demo dataset"
