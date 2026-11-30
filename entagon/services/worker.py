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
from entagon.ml import data_fetcher, risk, risk_and_exec
from entagon.ml.data_fetcher import CRYPTO_EXCHANGES
from entagon.ml.llm_brain import Decision
from entagon.models import Bot, MarketPrice, Position, Trade, User, WorkerRun
from entagon.secretbox import decrypt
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
        exit_reason=reason,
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


def wanted_stop(position: Position, price: float) -> tuple[float | None, str | None]:
    """Break-even and trailing rule: the stop this position should carry at `price`.

    Risk (R) is measured from entry to the stop the position opened with. At +`breakeven_at_r`
    R the stop goes to entry; past `trail_start_r` R it follows price, `trail_atr_multiple` ATRs
    behind (ATR frozen at entry). The rule only ever tightens, and never past the current price.
    """
    settings = get_settings()
    entry = float(position.entry_price)
    stop = float(position.sl_price) if position.sl_price is not None else (
        float(position.initial_sl_price) if position.initial_sl_price is not None else None
    )
    initial = float(position.initial_sl_price) if position.initial_sl_price is not None else stop
    if stop is None or initial is None:
        return None, None
    risk = abs(entry - initial)
    if risk <= 0:
        return None, None
    long = position.side == "long"
    move = (price - entry) if long else (entry - price)
    if move <= 0:
        return None, None
    candidate: float | None = None
    rule: str | None = None
    if move >= settings.breakeven_at_r * risk and long and stop < entry:
        candidate, rule = entry, "breakeven"
    if not long and move >= settings.breakeven_at_r * risk and stop > entry:
        candidate, rule = entry, "breakeven"
    if move >= settings.trail_start_r * risk:
        atr = float(position.atr_at_entry) if position.atr_at_entry is not None else risk
        distance = atr * settings.trail_atr_multiple
        trail = price - distance if long else price + distance
        if candidate is None or (trail > candidate if long else trail < candidate):
            candidate, rule = trail, "trail"
    if candidate is None:
        return None, None
    if long and candidate <= stop:
        return None, None
    if not long and candidate >= stop:
        return None, None
    if (long and candidate >= price) or (not long and candidate <= price):
        return None, None
    return round(candidate, 10), rule


def manage_stops(
    db: Session,
    user: User,
    platform_id: str,
    environment: str,
    symbol: str,
    price: float,
    *,
    modify: Callable[..., dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Apply the trailing rule to open positions; the book moves even if the broker refuses.

    A rejected broker update is reported in the event (`broker_error`) and the stop is still
    stored locally, so the paper book and the risk view stay consistent with what the bot
    intends. "modify_unsupported" is expected on venues without order editing.
    """
    events: list[dict[str, Any]] = []
    for position in open_positions(db, user.id, platform_id, environment, symbol):
        new_stop, rule = wanted_stop(position, price)
        if new_stop is None:
            continue
        old_stop = float(position.sl_price) if position.sl_price is not None else None
        position.sl_price = Decimal(str(new_stop))
        event: dict[str, Any] = {
            "symbol": symbol,
            "position_id": str(position.id),
            "stop_moved": {"from": old_stop, "to": new_stop},
            "rule": rule,
        }
        if environment != "paper" and modify is not None:
            try:
                event["broker"] = modify(
                    symbol=symbol,
                    side="buy" if position.side == "long" else "sell",
                    ticket=position.external_id,
                    stop_price=new_stop,
                    take_profit=float(position.tp_price) if position.tp_price is not None else None,
                    quantity=float(position.quantity),
                )
            except AppError as exc:
                event["broker_error"] = f"{exc.code}: {exc.message}"
            except Exception as exc:  # noqa: BLE001 - a broker hiccup must not stop the pass
                event["broker_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        events.append(event)
    db.commit()
    return events


def mark_and_manage(
    db: Session,
    user: User,
    platform_id: str,
    environment: str,
    symbol: str,
    price: float,
    now: datetime | None = None,
    *,
    modify: Callable[..., dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Trail the stops, mark open positions at the last price, close paper ones at stop/target."""
    events: list[dict[str, Any]] = manage_stops(
        db, user, platform_id, environment, symbol, price, modify=modify
    )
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


def _modify_callback(db: Session, user: User, platform, environment: str):
    """Broker stop-update callback for this platform, or None for paper."""
    if environment == "paper":
        return None
    kind = risk_and_exec.market_kind(platform.kind)

    def modify(*, symbol, side, ticket, stop_price, take_profit=None, quantity=0.0):
        kwargs: dict[str, Any] = {
            "kind": kind,
            "symbol": symbol,
            "side": side,
            "ticket": ticket,
            "stop_price": stop_price,
            "take_profit": take_profit,
            "quantity": quantity,
            "environment": environment,
            "platform_id": platform.id,
            "crypto_market": get_settings().crypto_market,
        }
        if kind == risk_and_exec.CRYPTO:
            credential = brain_service._credential(db, user, platform.id, environment)
            if credential is None:
                raise AppError("credential_required", f"Add a {environment} key for {platform.id}.", 409)
            kwargs["api_key"] = decrypt(credential.api_key_enc)
            kwargs["api_secret"] = decrypt(credential.api_secret_enc)
        return risk_and_exec.modify_position(**kwargs)

    return modify


def reconcile_positions(
    db: Session, user: User, bot: Bot, broker_positions
) -> list[dict[str, Any]]:
    """Compare the book with what the broker reports at the start of a pass.

    A book row the broker does not know about is either closed by hand outside Entagon or a
    leftover from a restart. It is reported either way; `reconcile_close_missing` also closes
    it locally at its last mark so the bot stops managing a position that no longer exists.
    """
    reported = {str(p.get("symbol")) for p in broker_positions}
    mismatches: list[dict[str, Any]] = []
    for position in open_positions(db, user.id, bot.platform_id, bot.environment):
        if position.symbol in reported:
            continue
        event = {
            "symbol": position.symbol,
            "position_id": str(position.id),
            "type": "missing_at_broker",
        }
        if get_settings().reconcile_close_missing:
            position.status = "closed"
            position.closed_at = datetime.now(timezone.utc)
            position.unrealized_pnl = Decimal("0")
            event["closed"] = True
        mismatches.append(event)
    if mismatches:
        db.commit()
    return mismatches


def run_bot(
    db: Session,
    bot: Bot,
    *,
    now: datetime | None = None,
    price_source: Callable[[str], float] | None = None,
    candle_source: Callable[[str, str, int], Any] | None = None,
    brain=None,
    sleep: Callable[[float], None] = time.sleep,
    broker_positions: Callable[[str], list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """One pass over one bot: price, manage, maybe trade. Never raises for a single symbol."""
    current = now or datetime.now(timezone.utc)
    summary: dict[str, Any] = {
        "bot_id": str(bot.id),
        "platform_id": bot.platform_id,
        "environment": bot.environment,
        "strategy": bot.strategy,
        "ai": bool(bot.ai_enabled),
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
    summary["shadow"] = bool(bot.shadow)
    modify = _modify_callback(db, user, platform, bot.environment)
    if settings.reconcile_on_pass and broker_positions is not None and bot.environment != "paper":
        try:
            summary["reconciliation"] = reconcile_positions(
                db, user, bot, broker_positions(bot.platform_id)
            )
        except Exception as exc:  # noqa: BLE001 - reconciliation is a report, not a blocker
            summary["reconciliation_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"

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
            events = mark_and_manage(
                db, user, bot.platform_id, bot.environment, symbol, price, current, modify=modify
            )
            summary["events"].extend(events)
            summary["closed"] += sum(1 for event in events if event.get("closed"))

            if pause is not None:
                summary["skipped"].append(f"{symbol}: paused until {summary['paused_until']}")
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
                    execute=not bot.shadow,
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
                    note = result.get("ml_note")
                    prefix = "shadow" if bot.shadow else ""
                    summary["skipped"].append(
                        f"{symbol}: {prefix} {result.get('decision', {}).get('action', 'WAIT')} — "
                        + "; ".join(result.get("risk_problems") or [])[:200]
                        + (f" ({note})" if note else "")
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
    trigger: str = "loop",
) -> dict[str, Any]:
    """One worker pass over every enabled bot (optionally for one user)."""
    started = time.monotonic()
    wall_start = datetime.now(timezone.utc)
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
                    "bot_id": str(bot.id),
                    "platform_id": bot.platform_id,
                    "environment": bot.environment,
                    "strategy": bot.strategy,
                    "ai": bool(bot.ai_enabled),
                    "orders": 0,
                    "closed": 0,
                    "skipped": [],
                    "errors": [{"code": exc.code, "message": exc.message}],
                    "events": [],
                }
            )
    finished = datetime.now(timezone.utc)
    result = {
        "at": (now or finished).isoformat(),
        "trigger": trigger,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "bots": len(summaries),
        "orders": sum(row["orders"] for row in summaries),
        "closed": sum(row["closed"] for row in summaries),
        "errors": [error for row in summaries for error in row["errors"]],
        "summaries": summaries,
    }
    record_run(db, user, result, started_at=wall_start, trigger=trigger)
    return result


def _compact_summary(row: dict[str, Any]) -> dict[str, Any]:
    """Trim one bot summary to JSON-safe history: counts, skip reasons, errors and event actions."""
    return {
        "bot_id": row.get("bot_id"),
        "platform_id": row.get("platform_id"),
        "environment": row.get("environment"),
        "strategy": row.get("strategy"),
        "ai": bool(row.get("ai", False)),
        "orders": int(row.get("orders", 0)),
        "closed": int(row.get("closed", 0)),
        "skipped": [str(item)[:200] for item in row.get("skipped", [])][:20],
        "errors": [
            {
                "symbol": error.get("symbol"),
                "code": error.get("code"),
                "message": str(error.get("message", ""))[:300],
            }
            for error in row.get("errors", [])
        ][:20],
        "events": [
            {key: event[key] for key in ("symbol", "status", "closed") if key in event}
            for event in row.get("events", [])
        ][:50],
    }


def record_run(
    db: Session,
    user: User | None,
    result: dict[str, Any],
    *,
    started_at: datetime,
    trigger: str,
) -> None:
    """Keep the pass in `worker_runs`. A history write must never break trading, so it is best effort."""
    from entagon.models import WorkerRun

    row = WorkerRun(
        user_id=user.id if user is not None else None,
        trigger=trigger,
        started_at=started_at,
        finished_at=datetime.now(timezone.utc),
        duration_ms=int(result.get("duration_ms", 0)),
        bots=int(result.get("bots", 0)),
        orders=int(result.get("orders", 0)),
        closed=int(result.get("closed", 0)),
        errors=[_compact_error(error) for error in result.get("errors", [])][:50],
        summaries=[_compact_summary(item) for item in result.get("summaries", [])][:50],
    )
    try:
        db.add(row)
        db.commit()
    except Exception:  # noqa: BLE001 - history is optional, a filled disk is not a stop signal
        db.rollback()


def _compact_error(error: dict[str, Any]) -> dict[str, Any]:
    return {
        "symbol": error.get("symbol"),
        "code": error.get("code"),
        "message": str(error.get("message", ""))[:300],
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


# Public name for callers outside this module (the worker status API).
seconds_to_next_candle = _seconds_to_next_candle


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
