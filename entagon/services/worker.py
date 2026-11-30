"""Worker: the loop that turns enabled bots into orders and keeps the book priced.

One pass (`run_once`) refreshes prices, marks every open position, closes paper positions that
came back through their stop or target, then asks each enabled bot for a trade. Rule
strategies use their registry signal; `ai_enabled` bots (and the AI EA strategy) go through the
hybrid brain, so every order passes the same risk gate and hardcoded guardrails.

Network calls go through `with_retries` with exponential backoff. A stopped bot — the kill
switch sets every bot to disabled — is never traded; a daily-drawdown pause is honoured by the
brain before it spends an LLM call.
"""

from __future__ import annotations

import dataclasses
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from entagon.config import get_settings
from entagon.db import get_session_factory
from entagon.errors import AppError
from entagon.ml import data_fetcher, risk
from entagon.ml.data_fetcher import CRYPTO_EXCHANGES
from entagon.ml.llm_brain import Decision
from entagon.models import Bot, MarketPrice, Position, Trade, User
from entagon.services import brain as brain_service
from entagon.services import strategies
from entagon.services.trading import require_platform

DEFAULT_INTERVAL = 60
FEE_RATE = Decimal("0.0004")
MAX_BACKOFF = 300

# One AI decision per candle per bot and symbol: the key is the bar that was forming when the
# decision was made, so a later pass inside the same candle answers HOLD without spending an ML
# round and a Gemini call on unchanged data.
_DECIDED_BAR: dict[tuple[str, str, str], str] = {}


def _bar_stamp(frame: Any) -> str | None:
    """Timestamp of the newest (still forming) candle in a frame, or None."""
    try:
        return str(frame.index[-1])
    except (AttributeError, IndexError):
        return None


def with_retries(
    fn: Callable[[], Any],
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    sleep: Callable[[float], None] = time.sleep,
    on_error: Callable[[int, Exception], None] | None = None,
) -> Any:
    """Call `fn`, retrying with exponential backoff; re-raise the last error."""
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - worker must survive every source error
            last = exc
            if on_error is not None:
                on_error(attempt, exc)
            if attempt == attempts:
                raise
            sleep(min(base_delay * (2 ** (attempt - 1)), max_delay))
    raise last  # pragma: no cover - loop always raises or returns


def refresh_price(
    db: Session,
    platform_id: str,
    symbol: str,
    *,
    market: str = "spot",
    price_source: Callable[[], float] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> float:
    """Fetch the last price (with retries) and store it for the live view and paper fills."""
    source = price_source or (lambda: data_fetcher.fetch_last_price(platform_id, symbol, market))
    price = float(with_retries(source, sleep=sleep))
    if price <= 0:
        raise AppError("market_data_unavailable", f"Non-positive price for {symbol}.", 503)
    row = db.get(MarketPrice, symbol)
    if row is None:
        row = MarketPrice(symbol=symbol, price=Decimal(str(price)), source=f"worker:{platform_id}")
        db.add(row)
    else:
        row.price = Decimal(str(price))
        row.source = f"worker:{platform_id}"
        row.updated_at = datetime.now(timezone.utc)
    db.commit()
    return price


def open_positions(
    db: Session, user_id, platform_id: str, environment: str, symbol: str | None = None
) -> list[Position]:
    query = select(Position).where(
        Position.user_id == user_id,
        Position.platform_id == platform_id,
        Position.environment == environment,
        Position.status == "open",
    )
    if symbol is not None:
        query = query.where(Position.symbol == symbol)
    return list(db.scalars(query))


def close_paper_position(
    db: Session, position: Position, price: float, reason: str, now: datetime | None = None
) -> Trade:
    """Simulate the broker fill for a paper position and book the trade with fees."""
    current = now or datetime.now(timezone.utc)
    exit_price = Decimal(str(price))
    direction = Decimal("1") if position.side == "long" else Decimal("-1")
    gross = (exit_price - position.entry_price) * position.quantity * direction
    fees = abs(exit_price * position.quantity) * FEE_RATE
    position.status = "closed"
    position.closed_at = current
    position.mark_price = exit_price
    position.unrealized_pnl = Decimal("0")
    trade = Trade(
        user_id=position.user_id,
        platform_id=position.platform_id,
        environment=position.environment,
        symbol=position.symbol,
        side=position.side,
        quantity=position.quantity,
        entry_price=position.entry_price,
        exit_price=exit_price,
        realized_pnl=(gross - fees).quantize(Decimal("0.00000001")),
        fees=fees.quantize(Decimal("0.00000001")),
        strategy=position.strategy,
        opened_at=position.opened_at,
        closed_at=current,
    )
    db.add(trade)
    db.commit()
    return trade


def _exit_reason(position: Position, price: float) -> str | None:
    stop, target = position.sl_price, position.tp_price
    if position.side == "long":
        if stop is not None and price <= float(stop):
            return "stop_loss"
        if target is not None and price >= float(target):
            return "take_profit"
    else:
        if stop is not None and price >= float(stop):
            return "stop_loss"
        if target is not None and price <= float(target):
            return "take_profit"
    return None


def mark_and_manage(
    db: Session,
    user: User,
    platform_id: str,
    environment: str,
    symbol: str,
    price: float,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Mark open positions at the last price; close paper ones that hit stop or target."""
    events: list[dict[str, Any]] = []
    for position in open_positions(db, user.id, platform_id, environment, symbol):
        direction = Decimal("1") if position.side == "long" else Decimal("-1")
        mark = Decimal(str(price))
        position.mark_price = mark
        position.unrealized_pnl = ((mark - position.entry_price) * position.quantity * direction).quantize(
            Decimal("0.00000001")
        )
        reason = _exit_reason(position, price)
        if reason is not None and environment == "paper":
            trade = close_paper_position(db, position, price, reason, now)
            events.append(
                {
                    "symbol": symbol,
                    "closed": reason,
                    "position_id": str(position.id),
                    "realized_pnl": float(trade.realized_pnl),
                }
            )
        else:
            events.append({"symbol": symbol, "status": reason or "marked"})
    db.commit()
    return events


def _asset_kind(platform_id: str) -> str:
    return "crypto" if platform_id in CRYPTO_EXCHANGES else "forex"


def _rule_decision(spec: strategies.StrategySpec, symbol: str, price: float, frame) -> Decision | None:
    action, reason = spec.signal(frame)
    if action not in {"BUY", "SELL"}:
        return None
    stop, target = strategies.protective_levels(spec, action, price, strategies.atr_value(frame))
    return Decision(action=action, symbol=symbol, sl_price=stop, tp_price=target, reason=reason)


def run_bot(
    db: Session,
    bot: Bot,
    *,
    now: datetime | None = None,
    price_source: Callable[[str], float] | None = None,
    candle_source: Callable[[str, str, int], Any] | None = None,
    brain=None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """One pass over one bot: price, manage, maybe trade. Never raises for a single symbol."""
    current = now or datetime.now(timezone.utc)
    summary: dict[str, Any] = {
        "platform_id": bot.platform_id,
        "environment": bot.environment,
        "strategy": bot.strategy,
        "orders": 0,
        "closed": 0,
        "skipped": [],
        "errors": [],
        "events": [],
    }
    if not bot.enabled:
        summary["skipped"].append("bot disabled (kill switch)")
        return summary

    user = db.get(User, bot.user_id)
    platform = require_platform(db, bot.platform_id)
    spec = strategies.get(bot.strategy)
    symbols = spec.symbols_for(_asset_kind(bot.platform_id))
    settings = get_settings()
    market = settings.crypto_market if _asset_kind(bot.platform_id) == "crypto" else "spot"
    account = brain_service.account_snapshot(db, user, bot.platform_id, bot.environment)
    pause = brain_service.active_pause(db, user, bot.platform_id, bot.environment, current)
    summary["paused_until"] = pause.paused_until.isoformat() if pause else None

    for symbol in symbols:
        try:
            price = refresh_price(
                db,
                bot.platform_id,
                symbol,
                market=market,
                price_source=(lambda s=symbol: price_source(s)) if price_source else None,
                sleep=sleep,
            )
            events = mark_and_manage(db, user, bot.platform_id, bot.environment, symbol, price, current)
            summary["events"].extend(events)
            summary["closed"] += sum(1 for event in events if event.get("closed"))

            if account.get("paused_until"):
                summary["skipped"].append(f"{symbol}: paused until {account['paused_until']}")
                continue
            if open_positions(db, user.id, bot.platform_id, bot.environment, symbol):
                summary["skipped"].append(f"{symbol}: position already open")
                continue

            if bot.ai_enabled or spec.uses_llm:
                limit = max(400, spec.min_bars)
                frame = (
                    candle_source(symbol, spec.timeframe, limit)
                    if candle_source
                    else data_fetcher.fetch_live_candles(
                        bot.platform_id, symbol, spec.timeframe, limit=limit, market=market
                    )
                )
                bar = _bar_stamp(frame)
                key = (str(bot.id), symbol, spec.timeframe)
                if bar is not None and _DECIDED_BAR.get(key, "") >= bar:
                    summary["skipped"].append(f"{symbol}: no new candle since {bar}")
                    continue
                result = brain_service.analyze(
                    db,
                    user,
                    bot.platform_id,
                    symbol,
                    timeframe=spec.timeframe,
                    environment=bot.environment,
                    bars=limit,
                    execute=True,
                    brain=brain,
                    strategy=bot.strategy,
                    candles=frame,
                    gate=True,
                )
                if bar is not None:
                    _DECIDED_BAR[key] = bar
                if result.get("gated"):
                    summary["skipped"].append(
                        f"{symbol}: ML below the confidence floor, LLM not called"
                    )
                elif result.get("executed"):
                    summary["orders"] += 1
                else:
                    summary["skipped"].append(
                        f"{symbol}: {result.get('decision', {}).get('action', 'WAIT')} — "
                        + "; ".join(result.get("risk_problems") or [])[:200]
                    )
                continue

            frame = (
                candle_source(symbol, spec.timeframe, max(spec.min_bars, 120))
                if candle_source
                else data_fetcher.fetch_live_candles(
                    bot.platform_id,
                    symbol,
                    spec.timeframe,
                    limit=max(spec.min_bars, 120),
                    market=market,
                )
            )
            decision = _rule_decision(spec, symbol, price, frame)
            if decision is None:
                summary["skipped"].append(f"{symbol}: no signal ({spec.name})")
                continue
            limits = risk.RiskLimits.from_settings(get_settings())
            # Rule strategies carry no ML probability, so the confidence floor does not apply;
            # every price, stop, sizing and drawdown check still does.
            limits = dataclasses.replace(limits, min_confidence=None)
            problems = risk.validate_decision(
                decision,
                symbol=symbol,
                price=price,
                atr=strategies.atr_value(frame),
                probability_up=0.5,
                equity=account["equity"],
                open_positions=account["open_positions"],
                open_same_symbol=[],
                realized_today=account["realized_today"],
                limits=limits,
            )
            if problems:
                summary["skipped"].append(f"{symbol}: " + "; ".join(problems)[:200])
                continue
            brain_service.execute_decision(
                db,
                user=user,
                platform=platform,
                environment=bot.environment,
                symbol=symbol,
                strategy=bot.strategy,
                decision=decision,
                price=price,
                equity=account["equity"],
                limits=limits,
                timeframe=spec.timeframe,
                currency=account["currency"],
            )
            summary["orders"] += 1
        except AppError as exc:
            summary["errors"].append({"symbol": symbol, "code": exc.code, "message": exc.message})
        except Exception as exc:  # noqa: BLE001 - one bad symbol must not stop the pass
            summary["errors"].append({"symbol": symbol, "code": "worker_error", "message": str(exc)[:300]})
    return summary


def run_once(
    db: Session,
    *,
    user: User | None = None,
    now: datetime | None = None,
    price_source: Callable[[str], float] | None = None,
    candle_source: Callable[[str, str, int], Any] | None = None,
    brain=None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """One worker pass over every enabled bot (optionally for one user)."""
    query = select(Bot).where(Bot.enabled.is_(True))
    if user is not None:
        query = query.where(Bot.user_id == user.id)
    bots = list(db.scalars(query))
    summaries = []
    for bot in bots:
        try:
            summaries.append(
                run_bot(
                    db,
                    bot,
                    now=now,
                    price_source=price_source,
                    candle_source=candle_source,
                    brain=brain,
                    sleep=sleep,
                )
            )
        except AppError as exc:
            summaries.append(
                {
                    "platform_id": bot.platform_id,
                    "environment": bot.environment,
                    "orders": 0,
                    "closed": 0,
                    "skipped": [],
                    "errors": [{"code": exc.code, "message": exc.message}],
                    "events": [],
                }
            )
    return {
        "at": (now or datetime.now(timezone.utc)).isoformat(),
        "bots": len(summaries),
        "orders": sum(row["orders"] for row in summaries),
        "closed": sum(row["closed"] for row in summaries),
        "errors": [error for row in summaries for error in row["errors"]],
        "summaries": summaries,
    }


def _seconds_to_next_candle(db: Session) -> float | None:
    """Seconds until the soonest enabled bot's candle opens, or None with no live bot."""
    names = db.execute(select(Bot.strategy).where(Bot.enabled.is_(True))).scalars().all()
    waits: list[float] = []
    for name in set(names):
        try:
            waits.append(data_fetcher.seconds_until_next_candle(strategies.get(name).timeframe))
        except Exception:  # noqa: BLE001 - an unknown strategy must not stop the worker
            continue
    return min(waits) if waits else None


def run_forever(interval: int = DEFAULT_INTERVAL, once: bool = False) -> None:
    """Worker entry point: pass after pass, waking just after each new candle, backing off on failure."""
    factory = get_session_factory()
    failures = 0
    while True:
        next_wake: float | None = None
        try:
            with factory() as db:
                summary = run_once(db)
                next_wake = _seconds_to_next_candle(db)
            print(
                f"[worker] {summary['at']} bots={summary['bots']} orders={summary['orders']} "
                f"closed={summary['closed']} errors={len(summary['errors'])}",
                flush=True,
            )
            failures = 0
        except Exception as exc:  # noqa: BLE001 - the loop must outlive one bad pass
            failures += 1
            print(f"[worker] pass failed ({failures}): {exc}", flush=True)
        if once:
            return
        pause = float(min(interval * max(1, 2 ** (failures - 1)), MAX_BACKOFF)) if failures else float(interval)
        if not failures and next_wake is not None:
            # Land just after the new candle opens; the 2 s cushion lets the exchange publish it.
            pause = max(1.0, min(pause, next_wake + 2.0))
        time.sleep(pause)
