"""Hybrid brain orchestration: candles -> XGBoost probability -> LLM risk manager -> risk gate
-> executor, with one `brain_runs` trace per attempt (prompt, reply, tokens, cost, latency).

Execution is opt-in: `analyze(...)` never trades unless `execute=True`, and even then the risk
gate can downgrade the trade to a no-op.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from entagon.config import get_settings
from entagon.errors import AppError
from entagon.ml import (
    data_fetcher,
    indicators,
    llm_brain,
    ml_engine,
    portfolio,
    risk,
    risk_and_exec,
    risk_manager,
)
from entagon.ml.llm_brain import LLMBrain, build_system_prompt, build_user_message, normalize_provider
from entagon.services import notifier, news as news_service, strategies, trade_history
from entagon.models import (
    Balance,
    BrainRun,
    Credential,
    NewsItem,
    OrderRecord,
    Platform,
    Position,
    RiskPause,
    Trade,
    User,
    UserSettings,
)
from entagon.secretbox import decrypt
from entagon.services.trading import require_credential, require_platform

STRATEGY = "xgb_llm_hybrid"


def _decrypt(value: str | None) -> str | None:
    return decrypt(value) if value else None


def _platform(db: Session, platform_id: str) -> Platform:
    return require_platform(db, platform_id)


def _credential(db: Session, user: User, platform_id: str, environment: str) -> Credential | None:
    return db.scalar(
        select(Credential).where(
            Credential.user_id == user.id,
            Credential.platform_id == platform_id,
            Credential.environment == environment,
        )
    )


# Fail at import if the frozen guardrail block was weakened.
risk_manager.assert_intact()


# A symbol whose auto-train failed is not retried on every pass; wait this long first.
_AUTOTRAIN_RETRY = timedelta(hours=6)
_AUTOTRAIN_FAILED: dict[tuple[str, str], datetime] = {}
# One scheduled retrain attempt per symbol per day, whatever its outcome.
_RETRAIN_ATTEMPTED: dict[tuple[str, str, Any], datetime] = {}


def _frame_atr(frame: pd.DataFrame) -> float:
    return strategies.atr_value(frame)


def _ml_or_autotrain(
    db: Session, user: User, platform: Platform, symbol: str, timeframe: str, frame: pd.DataFrame
) -> tuple[dict[str, Any] | None, str | None]:
    """Prediction for this candle, training the model first when the symbol has none.

    Returns `(None, note)` when no model can be trained: the pass then runs LLM-only instead of
    failing, so a fresh install with keys set still analyses every candle.
    """
    try:
        result = ml_engine.run_prediction(db, symbol, timeframe, frame, user_id=user.id)
        note = _maybe_retrain(db, user, platform, symbol, timeframe)
        return result, note
    except AppError as exc:
        if exc.code not in {"model_missing", "model_file_missing"}:
            raise
        reason = exc.message
    settings = get_settings()
    key = (symbol, timeframe)
    now = datetime.now(timezone.utc)
    failed_at = _AUTOTRAIN_FAILED.get(key)
    if not settings.ml_auto_train or (failed_at and now - failed_at < _AUTOTRAIN_RETRY):
        return None, f"ML model not available ({reason}); decision is LLM-only this pass."
    try:
        history = data_fetcher.fetch_history(
            platform.id, symbol, timeframe, years=settings.ml_history_years
        )
        ml_engine.train_model(
            history,
            symbol,
            timeframe,
            db=db,
            user_id=user.id,
            persist=True,
            enforce_gate=True,
        )
        result = ml_engine.run_prediction(db, symbol, timeframe, frame, user_id=user.id)
    except AppError as exc:
        _AUTOTRAIN_FAILED[key] = now
        return None, f"Auto-train for {symbol} {timeframe} did not ship a model ({exc.message}); decision is LLM-only this pass."
    except Exception as exc:  # noqa: BLE001 - a failed training must not stop the pass
        _AUTOTRAIN_FAILED[key] = now
        return None, f"Auto-train for {symbol} {timeframe} failed ({str(exc)[:200]}); decision is LLM-only this pass."
    _AUTOTRAIN_FAILED.pop(key, None)
    return result, f"Trained a fresh model for {symbol} {timeframe} from exchange history."


def _account_snapshot(db: Session, user: User, platform_id: str, environment: str) -> dict[str, Any]:
    balance = db.scalar(
        select(Balance).where(
            Balance.user_id == user.id,
            Balance.platform_id == platform_id,
            Balance.environment == environment,
        )
    )
    open_positions = list(
        db.scalars(
            select(Position).where(
                Position.user_id == user.id,
                Position.environment == environment,
                Position.status == "open",
            )
        )
    )
    day_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    realized_today = db.scalar(
        select(func.coalesce(func.sum(Trade.realized_pnl), 0)).where(
            Trade.user_id == user.id,
            Trade.environment == environment,
            Trade.closed_at >= day_start,
        )
    )
    return {
        "equity": float(balance.equity if balance else 0),
        "free": float(balance.free if balance else 0),
        "currency": balance.currency if balance else "USD",
        "open_positions": len(open_positions),
        "positions": [
            {
                "symbol": position.symbol,
                "side": position.side,
                "quantity": float(position.quantity),
                "entry_price": float(position.entry_price),
                "strategy": position.strategy,
            }
            for position in open_positions
        ],
        "realized_today": float(realized_today or 0),
    }


def _maybe_retrain(
    db: Session, user: User, platform: Platform, symbol: str, timeframe: str
) -> str | None:
    """Weekly refresh: retrain a shipped model that is older than `ml_retrain_days`.

    Best effort and once per day per symbol: a failed retrain keeps the model that is already
    serving, so the pass never loses its brain because a download was blocked.
    """
    settings = get_settings()
    if settings.ml_retrain_days <= 0:
        return None
    key = (symbol, timeframe, user.id)
    now = datetime.now(timezone.utc)
    attempted = _RETRAIN_ATTEMPTED.get(key)
    if attempted and now - attempted < timedelta(days=1):
        return None
    try:
        artifact = ml_engine.load_artifact(db, symbol, timeframe, user_id=user.id)
    except AppError:
        return None
    trained_at = artifact.trained_at
    if isinstance(trained_at, str):
        try:
            trained_at = datetime.fromisoformat(trained_at)
        except ValueError:
            return None
    if trained_at.tzinfo is None:
        trained_at = trained_at.replace(tzinfo=timezone.utc)
    age = now - trained_at
    if age < timedelta(days=settings.ml_retrain_days):
        return None
    _RETRAIN_ATTEMPTED[key] = now
    try:
        history = data_fetcher.fetch_history(
            platform.id, symbol, timeframe, years=settings.ml_history_years
        )
        report = ml_engine.train_model(
            history, symbol, timeframe, db=db, user_id=user.id, persist=True, enforce_gate=True
        )
    except AppError as exc:
        return f"Scheduled retrain for {symbol} {timeframe} kept the current model ({exc.code})."
    except Exception as exc:  # noqa: BLE001 - a refresh must not stop the pass
        return f"Scheduled retrain for {symbol} {timeframe} failed ({str(exc)[:160]})."
    auc = report.metrics.get("holdout", {}).get("auc")
    return f"Retrained {symbol} {timeframe} after {age.days} days; out-of-sample AUC {auc}."


def loss_cooldown(
    db: Session, user: User, symbol: str, environment: str, now: datetime | None = None
) -> datetime | None:
    """End of the block when the last `cooldown_losses` closes on `symbol` were all losses."""
    settings = get_settings()
    if settings.cooldown_losses <= 0 or settings.cooldown_hours <= 0:
        return None
    rows = list(
        db.scalars(
            select(Trade)
            .where(
                Trade.user_id == user.id,
                Trade.environment == environment,
                Trade.symbol == symbol,
            )
            .order_by(Trade.closed_at.desc())
            .limit(settings.cooldown_losses)
        )
    )
    if len(rows) < settings.cooldown_losses:
        return None
    if any(float(trade.realized_pnl) >= 0 for trade in rows):
        return None
    last_close = rows[0].closed_at
    if last_close.tzinfo is None:
        last_close = last_close.replace(tzinfo=timezone.utc)
    until = last_close + timedelta(hours=settings.cooldown_hours)
    current = now or datetime.now(timezone.utc)
    return until if until > current else None


def _contract_size(platform: Platform, symbol: str, environment: str) -> float:
    """Base units per lot on a funded MT5 account; paper forex is booked in units already."""
    if platform.kind != "forex" or environment == "paper":
        return 1.0
    try:
        spec = risk_and_exec.forex_spec(symbol, environment=environment)
    except Exception:  # noqa: BLE001 - an unreachable terminal must not stop the pass
        return 1.0
    return float(spec.get("trade_contract_size") or 1.0)


def _open_position_details(
    db: Session, user: User, platform_id: str, environment: str
) -> list[dict[str, Any]]:
    platform = db.get(Platform, platform_id)
    rows = db.scalars(
        select(Position).where(
            Position.user_id == user.id,
            Position.platform_id == platform_id,
            Position.environment == environment,
            Position.status == "open",
        )
    )
    details = []
    for row in rows:
        contract = _contract_size(platform, row.symbol, environment) if platform else 1.0
        details.append(
            {
                "symbol": row.symbol,
                "side": "buy" if row.side == "long" else "sell",
                "notional": float(row.entry_price) * float(row.quantity) * contract,
            }
        )
    return details


_SERIES_TTL = 900.0
_SERIES_CACHE: dict[tuple[str, str, str], tuple[float, list[float] | None]] = {}


def _candle_series(platform: Platform, symbol: str, timeframe: str) -> list[float] | None:
    """Closes for the correlation check, cached 15 minutes; None when the feed is unavailable."""
    import time as _time

    key = (platform.id, symbol, timeframe)
    cached = _SERIES_CACHE.get(key)
    now = _time.monotonic()
    if cached and now - cached[0] < _SERIES_TTL:
        return cached[1]
    try:
        frame = data_fetcher.fetch_live_candles(
            platform.id, symbol, timeframe, limit=120, market=get_settings().crypto_market
        )
        series = [float(v) for v in frame["close"].tolist()][-120:]
    except (AppError, KeyError):
        series = None
    _SERIES_CACHE[key] = (now, series)
    return series


def _equity_curve(
    db: Session, user: User, platform_id: str, environment: str, current_equity: float
) -> list[float]:
    """Equity path rebuilt from the last closed trades, ending at the current equity."""
    closed = list(
        db.scalars(
            select(Trade)
            .where(
                Trade.user_id == user.id,
                Trade.platform_id == platform_id,
                Trade.environment == environment,
            )
            .order_by(Trade.closed_at.desc())
            .limit(portfolio.CURVE_WINDOW)
        )
    )
    pnls = [float(trade.realized_pnl) for trade in reversed(closed)]
    curve: list[float] = []
    running = current_equity
    for pnl in reversed(pnls):
        curve.append(round(running, 2))
        running -= pnl
    curve.reverse()
    curve.append(current_equity)
    return curve


def _news_context(db: Session, platform: Platform, limit: int = 6) -> list[dict[str, Any]]:
    since = datetime.now(timezone.utc) - timedelta(hours=48)
    rows = db.scalars(
        select(NewsItem)
        .where(NewsItem.published_at >= since)
        .where((NewsItem.platform_id == platform.id) | (NewsItem.platform_id.is_(None)))
        .order_by(NewsItem.published_at.desc())
        .limit(limit)
    )
    return [
        {
            "title": row.title[:200],
            "source": row.source,
            "published_at": row.published_at.isoformat(),
        }
        for row in rows
    ]


def _brain(db: Session, user: User) -> tuple[LLMBrain, UserSettings]:
    settings_row = db.get(UserSettings, user.id)
    provider = (settings_row.ai_provider if settings_row else None) or get_settings().llm_provider
    model = (settings_row.ai_model if settings_row else None) or get_settings().llm_model
    api_key = _decrypt(settings_row.ai_api_key_enc) if settings_row else None
    brain = LLMBrain(provider=provider, model=model, api_key=api_key)
    if provider and normalize_provider(provider) != brain.provider:
        # No key for the stored provider but another one is exported: the stored model id
        # belongs to the old provider, so let the client pick its own default.
        brain = LLMBrain(provider=brain.provider, api_key=api_key)
    brain.fallbacks = llm_brain.build_fallbacks(get_settings(), brain.provider)
    return brain, settings_row


def _store_run(db: Session, **values) -> BrainRun:
    run = BrainRun(**values)
    db.add(run)
    db.flush()
    return run


# ------------------------------------------------------------------ hardcoded guardrails
def _platform_realized_today(
    db: Session, user: User, platform_id: str, environment: str, now: datetime | None = None
) -> float:
    current = now or datetime.now(timezone.utc)
    day_start = current.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    value = db.scalar(
        select(func.coalesce(func.sum(Trade.realized_pnl), 0)).where(
            Trade.user_id == user.id,
            Trade.platform_id == platform_id,
            Trade.environment == environment,
            Trade.closed_at >= day_start,
            Trade.closed_at < day_start + timedelta(days=1),
        )
    )
    return float(value or 0)


def active_pause(
    db: Session,
    user: User,
    platform_id: str,
    environment: str,
    now: datetime | None = None,
) -> RiskPause | None:
    """The pause currently in force for one account, if any."""
    current = now or datetime.now(timezone.utc)
    return db.scalar(
        select(RiskPause)
        .where(
            RiskPause.user_id == user.id,
            RiskPause.platform_id == platform_id,
            RiskPause.environment == environment,
            RiskPause.paused_until > current,
        )
        .order_by(RiskPause.paused_until.desc())
        .limit(1)
    )


def guard_daily_drawdown(
    db: Session,
    user: User,
    platform_id: str,
    environment: str,
    equity: float,
    now: datetime | None = None,
) -> RiskPause | None:
    """Rule 2: record the pause the first time today's loss reaches the hard limit.

    Returns the pause in force (new or earlier), or None when trading may continue.
    """
    current = now or datetime.now(timezone.utc)
    pause = active_pause(db, user, platform_id, environment, current)
    if pause is not None:
        return pause

    realized = _platform_realized_today(db, user, platform_id, environment, current)
    if not risk_manager.drawdown_breached(equity, realized):
        return None

    day = current.astimezone(timezone.utc).date()
    pause = db.scalar(
        select(RiskPause).where(
            RiskPause.user_id == user.id,
            RiskPause.platform_id == platform_id,
            RiskPause.environment == environment,
            RiskPause.day == day,
        )
    )
    if pause is None:
        pause = RiskPause(
            user_id=user.id,
            platform_id=platform_id,
            environment=environment,
            day=day,
            equity=Decimal(str(round(equity, 8))),
            realized_pnl=Decimal(str(round(realized, 8))),
            loss_pct=Decimal(str(round(risk_manager.loss_pct_of_equity(equity, realized), 4))),
            reason=risk_manager.drawdown_reason(equity, realized),
            paused_until=risk_manager.next_utc_midnight(current),
        )
        db.add(pause)
        db.commit()
    return pause


def pause_error(pause: RiskPause) -> AppError:
    return AppError(
        "daily_drawdown_pause",
        pause.reason,
        409,
        {
            "paused_until": pause.paused_until.isoformat(),
            "loss_pct": float(pause.loss_pct),
            "limit_pct": risk_manager.GUARDRAILS.daily_drawdown_limit_pct,
            "environment": pause.environment,
            "platform_id": pause.platform_id,
        },
    )


def list_pauses(db: Session, user: User, now: datetime | None = None) -> list[RiskPause]:
    current = now or datetime.now(timezone.utc)
    return list(
        db.scalars(
            select(RiskPause)
            .where(RiskPause.user_id == user.id, RiskPause.paused_until > current)
            .order_by(RiskPause.paused_until.asc())
        )
    )


def guard_payload() -> dict[str, Any]:
    """The hardcoded limits plus any pause in force, for the API and CLI."""
    payload = risk_manager.describe()
    payload["rules"] = [
        {"rule": rule, "value": value} for rule, value in risk_manager.iter_rules()
    ]
    return payload


def analyze(
    db: Session,
    user: User,
    platform_id: str,
    symbol: str,
    timeframe: str = "1h",
    environment: str = "paper",
    bars: int = 400,
    execute: bool = False,
    brain: LLMBrain | None = None,
    candles=None,
    strategy: str = STRATEGY,
    gate: bool = False,
) -> dict[str, Any]:
    """ML report -> LLM gate -> risk gate -> optional execution, traced in `brain_runs`.

    `gate=True` is the bot loop's quota rule: when the ML probability is below
    `ml_min_confidence` the LLM is not called at all and the run is stored as `gated`.
    """
    app = get_settings()
    platform = _platform(db, platform_id)
    symbol = risk.canonical_symbol(symbol)
    if environment not in ("paper", "testnet", "live"):
        raise AppError("invalid_environment", "environment must be paper, testnet or live.", 422)
    if bars < 300:
        raise AppError("not_enough_bars", "Request at least 300 candles for the indicator warm-up.", 422)
    if environment != "paper":
        require_credential(db, user, platform_id, environment)

    frame = candles if candles is not None else data_fetcher.fetch_live_candles(
        platform_id, symbol, timeframe, limit=bars, market=get_settings().crypto_market
    )
    if len(frame) < 300:
        raise AppError(
            "not_enough_bars",
            f"Only {len(frame)} candles arrived for {symbol} {timeframe}; needs 300+.",
            503,
        )
    ml_result, ml_note = _ml_or_autotrain(db, user, platform, symbol, timeframe, frame)
    account = _account_snapshot(db, user, platform_id, environment)
    account["open_same_symbol"] = [
        position["side"]
        for position in account["positions"]
        if risk.canonical_symbol(position["symbol"]) == symbol
    ]
    limits = risk.RiskLimits.from_settings(app)
    pause = guard_daily_drawdown(db, user, platform_id, environment, account["equity"])
    account["paused_until"] = pause.paused_until.isoformat() if pause else None
    if pause is not None and execute:
        raise pause_error(pause)
    if ml_result is not None:
        close = float(ml_result["close"])
        atr = float(ml_result["features"]["atr_pct"]) * close
        ml_context = {
            "horizon_bars": ml_result["horizon"],
            "label_kind": ml_result.get("label_kind", "direction"),
            "probability_up": ml_result["probability_up"],
            "probability_down": ml_result["probability_down"],
            "probability_tradeable": ml_result.get("probability_tradeable"),
            "model_version": ml_result["model_version"],
            "model_metrics": ml_result["model_metrics"],
            "indicators": ml_result["features"],
        }
    else:
        close = float(frame["close"].iloc[-1])
        atr = _frame_atr(frame)
        ml_context = None
        # No probability exists without a model, so the confidence floor has nothing to check.
        limits = replace(limits, min_confidence=None)

    context = {
        "symbol": symbol,
        "platform": platform.id,
        "asset_class": platform.kind,
        "timeframe": timeframe,
        "entry_price": close,
        "atr_14": round(atr, 8),
        "ml": ml_context,
        "account": {
            "equity": account["equity"],
            "free_margin": account["free"],
            "currency": account["currency"],
            "open_positions": account["open_positions"],
            "open_same_symbol": account["open_same_symbol"],
            "realized_today": account["realized_today"],
            "daily_loss_limit_pct": limits.daily_loss_limit_pct,
        },
        "limits": limits.as_prompt_values(),
        "news": _news_context(db, platform),
        "news_sentiment": news_service.sentiment_line(db, platform.id),
        "higher_timeframes": indicators.higher_timeframes(frame, timeframe),
        "structure": indicators.support_resistance(frame),
        "recent_closes": [round(float(value), 8) for value in frame["close"].tail(12)],
        "notes": [ml_note] if ml_note else [],
    }

    brain = brain or _brain(db, user)[0]
    # `probability` is the model's "is there anything to trade here" score and gates the LLM.
    # A regime model answers that directly; a direction model answers per side, so its score is
    # the larger of the two. The risk gate below needs the probability of the side actually
    # proposed, so a direction model passes no `confidence` and lets the gate read probability_up.
    confidence: float | None = None
    if ml_result is not None:
        probability = float(ml_result.get("probability_tradeable") or max(
            float(ml_result["probability_up"]), float(ml_result["probability_down"] or 0)
        ))
        if ml_result.get("label_kind") == "regime":
            confidence = probability
    else:
        probability = 0.5
    if gate and limits.min_confidence is not None and probability < limits.min_confidence:
        decision = llm_brain.Decision(
            action="WAIT",
            symbol=symbol,
            sl_price=0.0,
            tp_price=0.0,
            reason=(
                f"P(tradeable)={probability:.2f} is below the {limits.min_confidence:.2f} floor: "
                "sideways market, no LLM call spent."
            ),
        )
        run = _store_run(
            db,
            user_id=user.id,
            platform_id=platform_id,
            environment=environment,
            symbol=symbol,
            timeframe=timeframe,
            provider=brain.provider,
            model=brain.model,
            action="WAIT",
            status="gated",
            ml=ml_result,
            request={"gated": True, "probability": probability, "threshold": limits.min_confidence,
                     "context": context},
            response={"decision": decision.model_dump(), "llm_skipped": True},
        )
        db.commit()
        return {
            "run_id": str(run.id),
            "symbol": symbol,
            "timeframe": timeframe,
            "environment": environment,
            "ml": ml_result,
            "decision": decision.model_dump(),
            "risk_problems": [],
            "executed": False,
            "order": None,
            "gated": True,
            "usage": {
                "provider": brain.provider,
                "model": brain.model,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cost_usd": 0.0,
                "latency_ms": 0,
                "attempts": 0,
            },
            "account": {
                "equity": account["equity"],
                "currency": account["currency"],
                "open_positions": account["open_positions"],
                "realized_today": account["realized_today"],
                "paused_until": account["paused_until"],
            },
            "guardrails": risk_manager.describe(),
        }

    prompt = build_system_prompt(limits.as_prompt_values())
    user_message = build_user_message(context)
    base = {
        "user_id": user.id,
        "platform_id": platform_id,
        "environment": environment,
        "symbol": symbol,
        "timeframe": timeframe,
        "provider": brain.provider,
        "model": brain.model,
        "prompt_version": llm_brain.PROMPT_VERSION,
        "prompt_hash": hashlib.sha256(f"{prompt}\n{user_message}".encode()).hexdigest(),
        "ml": ml_result,
        "request": {"system": prompt, "user": user_message, "context": context},
    }
    try:
        decision, result = brain.decide(context, limits.as_prompt_values())
    except AppError as exc:
        _store_run(
            db,
            **base,
            status="error",
            error=f"{exc.code}: {exc.message}",
            response={"detail": exc.message, "details": exc.details or {}},
        )
        db.commit()
        raise

    problems = risk.validate_decision(
        decision,
        symbol=symbol,
        price=close,
        atr=atr,
        probability_up=float(ml_result["probability_up"]) if ml_result is not None else 0.5,
        confidence=confidence,
        equity=account["equity"],
        open_positions=account["open_positions"],
        open_same_symbol=account["open_same_symbol"],
        realized_today=account["realized_today"],
        limits=limits,
    )
    if decision.action != "WAIT":
        cooldown_until = loss_cooldown(db, user, symbol, environment)
        if cooldown_until is not None:
            problems.append(
                f"cooldown_active: the last {get_settings().cooldown_losses} closes on {symbol} "
                f"were losses; new entries until {cooldown_until.isoformat()}."
            )
        limits_now = get_settings()
        open_details = _open_position_details(db, user, platform.id, environment)
        side = "buy" if decision.action == "BUY" else "sell"
        candidate_series = [float(v) for v in frame["close"].tolist()][-120:]
        series_by_symbol = {
            str(row["symbol"]): _candle_series(platform, str(row["symbol"]), timeframe)
            for row in open_details
        }
        problems.extend(
            portfolio.correlation_problems(
                symbol,
                side,
                open_details,
                candidate_series,
                {k: v for k, v in series_by_symbol.items() if v},
                limits_now.max_correlation,
            )
        )
        estimated_qty = float(
            risk.position_size(
                account["equity"], limits.risk_per_trade_pct, close, float(decision.sl_price)
            )
        )
        problems.extend(
            portfolio.exposure_problems(
                side,
                estimated_qty * close,
                account["equity"],
                open_details,
                limits_now.max_directional_exposure,
            )
        )
    throttle, throttle_note = portfolio.throttle_factor(
        _equity_curve(db, user, platform.id, environment, account["equity"]),
        get_settings().equity_throttle_drawdown_pct,
    )
    exec_risk_pct = limits.risk_per_trade_pct * throttle
    run = _store_run(
        db,
        **base,
        action=decision.action,
        status="ok" if not problems else "rejected",
        error="; ".join(problems) if problems else None,
        response={"decision": decision.model_dump(), "risk_problems": problems, "usage": {
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "cost_usd": result.cost_usd,
            "attempts": result.attempts,
        }},
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        cost_usd=Decimal(str(result.cost_usd)),
        latency_ms=result.latency_ms,
    )

    order: dict[str, Any] | None = None
    if execute and decision.action != "WAIT" and not problems:
        order = _execute(
            db,
            user=user,
            platform=platform,
            environment=environment,
            run=run,
            symbol=symbol,
            strategy=strategy,
            decision=decision,
            price=close,
            equity=account["equity"],
            limits=limits,
            timeframe=timeframe,
            currency=account["currency"],
            atr=atr,
            risk_pct=exec_risk_pct,
        )
        run.executed = True
        run.order = order
    db.commit()

    return {
        "run_id": str(run.id),
        "symbol": symbol,
        "timeframe": timeframe,
        "environment": environment,
        "ml": ml_result,
        "ml_note": ml_note,
        "decision": decision.model_dump(),
        "risk_problems": problems,
        "risk_throttle": {"factor": throttle, "note": throttle_note},
        "executed": bool(run.executed),
        "order": order,
        "usage": {
            "provider": result.provider,
            "model": result.model,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "cost_usd": result.cost_usd,
            "latency_ms": result.latency_ms,
            "attempts": result.attempts,
            "note": result.note,
        },
        "account": {
            "equity": account["equity"],
            "currency": account["currency"],
            "open_positions": account["open_positions"],
            "realized_today": account["realized_today"],
            "paused_until": account["paused_until"],
        },
        "guardrails": risk_manager.describe(),
    }


def _execute(
    db: Session,
    *,
    user: User,
    platform: Platform,
    environment: str,
    run: BrainRun | None,
    symbol: str,
    strategy: str,
    decision,
    price: float,
    equity: float,
    limits: risk.RiskLimits,
    timeframe: str | None = None,
    currency: str | None = None,
    atr: float | None = None,
    risk_pct: float | None = None,
) -> dict[str, Any]:
    """Guardrails -> sizing -> exchange (with attached SL/TP) -> position row -> ledger -> report."""
    # Defence in depth: re-check the hard rules at the moment of execution.
    pause = active_pause(db, user, platform.id, environment)
    if pause is not None:
        raise pause_error(pause)
    if environment != "paper" and get_settings().max_spread_pct > 0:
        quote = data_fetcher.fetch_quote(
            platform.id, symbol, market=get_settings().crypto_market if platform.kind == "crypto" else "spot"
        )
        problems = portfolio.spread_problem(
            quote.get("spread_pct"), get_settings().max_spread_pct, symbol
        )
        if problems:
            raise AppError("spread_too_wide", problems[0], 409, quote)
    kind = risk_and_exec.market_kind(platform.kind)
    spec = None
    if kind == risk_and_exec.FOREX and environment != "paper":
        spec = risk_and_exec.forex_spec(symbol, environment=environment)
    order_plan = risk_and_exec.plan(
        kind=kind,
        symbol=symbol,
        decision=decision,
        price=price,
        equity=equity,
        risk_pct=risk_pct if risk_pct is not None else limits.risk_per_trade_pct,
        spec=spec,
    )
    side, quantity = order_plan.side, order_plan.quantity
    order_row = OrderRecord(
        user_id=user.id,
        brain_run_id=run.id if run else None,
        platform_id=platform.id,
        environment=environment,
        symbol=symbol,
        side=side,
        quantity=quantity,
        entry_price=Decimal(str(price)),
        sl_price=Decimal(str(decision.sl_price)),
        tp_price=Decimal(str(decision.tp_price)),
        request={
            "decision": decision.model_dump(),
            "risk_per_trade_pct": limits.risk_per_trade_pct,
        },
    )
    db.add(order_row)
    db.flush()
    try:
        if environment == "paper":
            response = risk_and_exec.execute(order_plan, environment="paper")
        elif kind == risk_and_exec.CRYPTO:
            credential = _credential(db, user, platform.id, environment)
            if credential is None:
                raise AppError("credential_required", f"Add a {environment} key for {platform.id}.", 409)
            response = risk_and_exec.execute(
                order_plan,
                environment=environment,
                platform_id=platform.id,
                api_key=decrypt(credential.api_key_enc),
                api_secret=decrypt(credential.api_secret_enc),
                crypto_market=get_settings().crypto_market,
            )
        else:
            require_credential(db, user, platform.id, environment)
            response = risk_and_exec.execute(order_plan, environment=environment)
    except AppError as exc:
        order_row.status = "rejected"
        order_row.error = f"{exc.code}: {exc.message}"
        order_row.response = {"details": exc.details or {}}
        db.commit()
        raise

    order_row.status = response.get("status", "filled")
    order_row.response = response
    order_row.broker_order_id = str(response.get("order_id") or response.get("entry", {}).get("id") or "")
    fill_price = float(response.get("price") or price)
    position = Position(
        user_id=user.id,
        platform_id=platform.id,
        environment=environment,
        external_id=order_row.broker_order_id or f"order-{order_row.id}",
        symbol=symbol,
        side="long" if side == "buy" else "short",
        quantity=quantity,
        entry_price=Decimal(str(fill_price)),
        mark_price=Decimal(str(fill_price)),
        sl_price=Decimal(str(decision.sl_price)),
        tp_price=Decimal(str(decision.tp_price)),
        initial_sl_price=Decimal(str(decision.sl_price)),
        atr_at_entry=Decimal(str(atr)) if atr else None,
        unrealized_pnl=Decimal("0"),
        strategy=strategy,
        status="open",
        opened_at=datetime.now(timezone.utc),
    )
    db.add(position)
    db.flush()
    order_row.position_id = position.id
    fill = {
        "time": position.opened_at.isoformat(timespec="seconds"),
        "environment": environment,
        "platform_id": platform.id,
        "symbol": symbol,
        "timeframe": timeframe,
        "action": decision.action,
        "side": side,
        "quantity": float(quantity),
        "entry_price": fill_price,
        "sl_price": decision.sl_price,
        "tp_price": decision.tp_price,
        "risk_pct": limits.risk_per_trade_pct,
        "equity": round(float(equity), 2),
        "currency": currency,
        "order_id": str(order_row.id),
        "position_id": str(position.id),
        "provider": getattr(run, "provider", None),
        "model": getattr(run, "model", None),
        "protection": response.get("protection") or {"status": "none"},
        "reason": decision.reason,
    }
    try:
        ledger: str = str(trade_history.append_trade(fill))
    except OSError as exc:
        ledger = f"failed: {type(exc).__name__}"
    report = notifier.notify_trade(fill)
    return {
        "order_id": str(order_row.id),
        "status": order_row.status,
        "side": side,
        "quantity": float(quantity),
        "entry_price": fill_price,
        "sl_price": decision.sl_price,
        "tp_price": decision.tp_price,
        "protection": response.get("protection"),
        "position_id": str(position.id),
        "trade_history": ledger,
        "notification": report,
    }


def execute_decision(
    db: Session,
    *,
    user: User,
    platform: Platform,
    environment: str,
    symbol: str,
    strategy: str,
    decision,
    price: float,
    equity: float,
    limits: risk.RiskLimits,
    timeframe: str | None = None,
    currency: str | None = None,
) -> dict[str, Any]:
    """Execute a rule-strategy decision without an LLM run; guardrails and risk gate differ in no way."""
    return _execute(
        db,
        user=user,
        platform=platform,
        environment=environment,
        run=None,
        symbol=symbol,
        strategy=strategy,
        decision=decision,
        price=price,
        equity=equity,
        limits=limits,
        timeframe=timeframe,
        currency=currency,
    )


def account_snapshot(
    db: Session, user: User, platform_id: str, environment: str
) -> dict[str, Any]:
    return _account_snapshot(db, user, platform_id, environment)


def train(
    db: Session,
    user: User,
    platform_id: str,
    symbol: str,
    timeframe: str = "1h",
    years: float = 3.0,
    horizon: int | None = None,
    market: str = "spot",
) -> dict[str, Any]:
    platform = _platform(db, platform_id)
    symbol = risk.canonical_symbol(symbol)
    if not 0.25 <= years <= 10:
        raise AppError("invalid_years", "years must be between 0.25 and 10.", 422)
    candles = data_fetcher.fetch_history(platform_id, symbol, timeframe, years=years, market=market)
    report = ml_engine.train_model(
        candles,
        symbol=symbol,
        timeframe=timeframe,
        horizon=horizon,
        db=db,
        user_id=user.id,
        enforce_gate=True,
    )
    payload = report.as_dict()
    payload["candles"] = len(candles)
    payload["data_from"] = str(candles.index[0])
    payload["data_to"] = str(candles.index[-1])
    payload["platform"] = platform.id
    return payload


def recent_runs(db: Session, user: User, limit: int = 20) -> list[BrainRun]:
    return list(
        db.scalars(
            select(BrainRun)
            .where(BrainRun.user_id == user.id)
            .order_by(BrainRun.created_at.desc())
            .limit(limit)
        )
    )
