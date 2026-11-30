"""Feature board: every capability the desk ships, and whether it is switched on right now.

Built from live state (bots, credentials, trained models, worker passes, news, the .env
guardrail settings), so a switch flipped in the UI shows up here on the next load.
"""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from entagon.api.worker import RECENT_SECONDS, _mine
from entagon.config import get_settings
from entagon.db import get_db
from entagon.deps import get_current_user, get_user_settings
from entagon.models import Bot, Credential, ModelArtifact, NewsItem, User, WorkerRun
from entagon.schemas import FeatureOut, FeaturesOut

router = APIRouter(prefix="/features", tags=["features"])


def _plural(count, singular: str, plural: str | None = None) -> str:
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


def _names(values) -> str:
    return ", ".join(sorted(values))


def _item(key, label, group, on, detail, hint, where=None, link=None) -> FeatureOut:
    return FeatureOut(
        key=key, label=label, group=group, on=bool(on), detail=detail, hint=hint, where=where, link=link
    )


@router.get("", response_model=FeaturesOut)
def read_features(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cfg = get_settings()
    user_settings = get_user_settings(db, user.id)
    db.commit()

    bots = db.scalars(select(Bot).where(Bot.user_id == user.id)).all()
    armed = [bot for bot in bots if bot.enabled]
    ai_armed = [bot for bot in armed if bot.ai_enabled]
    shadow = [bot for bot in armed if bot.shadow]
    live = [bot for bot in armed if bot.environment == "live"]

    credentials = db.scalars(select(Credential).where(Credential.user_id == user.id)).all()
    by_env: dict[str, int] = {}
    for row in credentials:
        by_env[row.environment] = by_env.get(row.environment, 0) + 1

    artifacts = db.scalars(
        select(ModelArtifact).where(
            (ModelArtifact.user_id == user.id) | ModelArtifact.user_id.is_(None)
        )
    ).all()
    models = {(row.symbol, row.timeframe) for row in artifacts}
    trained_at = max((row.trained_at for row in artifacts), default=None)

    last_pass = db.scalars(
        select(WorkerRun).where(_mine(user)).order_by(WorkerRun.started_at.desc()).limit(1)
    ).first()
    pass_age = None
    if last_pass is not None:
        pass_age = max(0.0, (datetime.now(timezone.utc) - last_pass.started_at).total_seconds())
    loop_fresh = pass_age is not None and pass_age <= RECENT_SECONDS
    if loop_fresh:
        loop_detail = f"Last pass {int(pass_age)}s ago ({last_pass.trigger})."
    elif pass_age is not None:
        loop_detail = f"Last pass {int(pass_age // 60)} min ago, so the loop is not running."
    else:
        loop_detail = "No pass recorded yet."

    since = datetime.now(timezone.utc) - timedelta(hours=24)
    headlines = (
        db.scalar(select(func.count()).select_from(NewsItem).where(NewsItem.published_at >= since))
        or 0
    )

    failover = [v.strip() for v in (cfg.market_failover_exchanges or "").split(",") if v.strip()]
    telegram = bool((cfg.telegram_bot_token or "").strip() and (cfg.telegram_chat_id or "").strip())
    ai_key = bool(user_settings.ai_api_key_enc)
    guard_exposure = cfg.max_correlation > 0 or cfg.max_directional_exposure > 0

    items = [
        _item(
            "bot_trading", "Bot trading", "Trading", armed,
            f"{len(armed)} of {len(bots)} bot(s) armed: {_names(b.platform_id for b in armed)}."
            if armed else "No bot is armed, so nothing is traded.",
            "Open Select Platform, pick a venue and switch Bot on.",
            "Select Platform", "#/platforms",
        ),
        _item(
            "worker_loop", "Worker loop", "Trading", loop_fresh, loop_detail,
            "Run `entagon worker` so the bot checks every new candle, or press Run one pass.",
            "Worker history", "#/worker",
        ),
        _item(
            "ai_ea", "AI EA (discretionary)", "Trading", ai_armed,
            f"On for {_names(b.platform_id for b in ai_armed)} using "
            f"{user_settings.ai_provider} / {user_settings.ai_model}."
            if ai_armed else "No armed bot hands its decisions to the AI.",
            "Switch AI EA on for an armed platform." if ai_key
            else "Save an AI provider key in Settings, then switch AI EA on a platform.",
            "Select Platform" if ai_key else "Settings", "#/platforms" if ai_key else "#/settings",
        ),
        _item(
            "shadow_mode", "Shadow mode", "Trading", shadow,
            f"{_names(b.platform_id for b in shadow)} record decisions without sending orders."
            if shadow else "Off: every armed bot sends real orders for its environment.",
            "A shadow bot grades the brain without risking capital.",
        ),
        _item(
            "live_execution", "Live money", "Trading", live,
            f"Armed on live: {_names(b.platform_id for b in live)}."
            if live else "No bot trades live money (paper or testnet only).",
            "Set a platform to Live and save live credentials first.",
            "Select Platform", "#/platforms",
        ),
        _item(
            "broker_credentials", "Broker API keys", "Trading", credentials,
            f"{len(credentials)} saved ("
            + ", ".join(f"{env} {count}" for env, count in sorted(by_env.items()))
            + ")." if credentials else "No exchange key saved; paper trading still works.",
            "Save the platform API key and secret in Settings.",
            "Settings", "#/settings",
        ),
        _item(
            "ai_key", "AI provider key", "AI brain", ai_key,
            f"{user_settings.ai_provider} / {user_settings.ai_model} (key {user_settings.ai_key_hint})."
            if ai_key else "No AI key saved, so the AI EA cannot decide.",
            "Paste the provider key in Settings and press Save.",
            "Settings", "#/settings",
        ),
        _item(
            "ml_model", "Trained ML model", "AI brain", models,
            f"{len(models)} model(s): "
            + _names(f"{symbol} {timeframe}" for symbol, timeframe in models)
            + (f", last trained {trained_at.date().isoformat()}." if trained_at else ".")
            if models else "No model has passed the quality gate yet.",
            "Run `entagon brain train`; only models that beat the baseline are kept.",
        ),
        _item(
            "auto_train", "Auto-train when missing", "AI brain", cfg.ml_auto_train,
            "A missing model is trained from public history before the first decision."
            if cfg.ml_auto_train else "A missing model stops the pass with model_missing.",
            "ENTAGON_ML_AUTO_TRAIN in .env.",
        ),
        _item(
            "retrain_schedule", "Scheduled retraining", "AI brain", cfg.ml_retrain_days > 0,
            f"Models older than {_plural(f'{cfg.ml_retrain_days:g}', 'day')} are retrained on the next pass."
            if cfg.ml_retrain_days > 0 else "Models are never retrained automatically.",
            "ENTAGON_ML_RETRAIN_DAYS in .env (0 turns it off).",
        ),
        _item(
            "regime_label", "Regime prediction", "AI brain", cfg.ml_label == "regime",
            f"Predicts a move of at least {cfg.ml_regime_atr_multiple:g} ATR within {cfg.ml_horizon} bars."
            if cfg.ml_label == "regime" else f"Predicts close direction over {cfg.ml_horizon} bars.",
            "ENTAGON_ML_LABEL=regime in .env.",
        ),
        _item(
            "news_sentiment", "News for the AI", "Signals", headlines > 0,
            f"{_plural(headlines, 'headline')} in the last 24 h feed the AI EA."
            if headlines else "No recent headlines, so the AI decides without news.",
            "Open News and press Sync.",
            "News", "#/news",
        ),
        _item(
            "market_failover", "Market data failover", "Signals", failover,
            f"Backup venues: {', '.join(failover)}." if failover else "Only the platform feed is used.",
            "ENTAGON_MARKET_FAILOVER_EXCHANGES in .env.",
        ),
        _item(
            "telegram_alerts", "Telegram alerts", "Signals", telegram,
            "Filled trades are posted to your Telegram chat."
            if telegram else "No Telegram token or chat id set.",
            "ENTAGON_TELEGRAM_BOT_TOKEN and ENTAGON_TELEGRAM_CHAT_ID in .env.",
        ),
        _item(
            "daily_loss_limit", "Daily loss limit", "Risk guardrails", cfg.daily_loss_limit_pct > 0,
            f"A bot pauses for the day after a {cfg.daily_loss_limit_pct:g}% loss."
            if cfg.daily_loss_limit_pct > 0 else "No daily loss pause.",
            "ENTAGON_DAILY_LOSS_LIMIT_PCT in .env.",
        ),
        _item(
            "max_positions", "Open position cap", "Risk guardrails", cfg.max_open_positions > 0,
            f"At most {_plural(cfg.max_open_positions, 'open position')} at once.",
            "ENTAGON_MAX_OPEN_POSITIONS in .env.",
        ),
        _item(
            "trailing_stop", "Break-even and trailing stop", "Risk guardrails",
            cfg.trail_atr_multiple > 0,
            f"Stop trails {cfg.trail_atr_multiple:g} ATR behind price after {cfg.trail_start_r:g}R."
            if cfg.trail_atr_multiple > 0 else "Stops stay where they were placed.",
            "ENTAGON_TRAIL_ATR_MULTIPLE in .env.",
        ),
        _item(
            "cooldown", "Loss cooldown", "Risk guardrails", cfg.cooldown_losses > 0,
            f"After {cfg.cooldown_losses} losses in a row a bot waits {cfg.cooldown_hours:g} h."
            if cfg.cooldown_losses > 0 else "A losing bot keeps entering immediately.",
            "ENTAGON_COOLDOWN_LOSSES in .env.",
        ),
        _item(
            "correlation_guard", "Exposure and correlation cap", "Risk guardrails", guard_exposure,
            f"Same-side exposure capped at {cfg.max_directional_exposure:g}x equity; "
            f"correlation above {cfg.max_correlation:g} is refused."
            if guard_exposure else "Direction and correlation are not checked.",
            "ENTAGON_MAX_CORRELATION and ENTAGON_MAX_DIRECTIONAL_EXPOSURE in .env.",
        ),
        _item(
            "equity_throttle", "Drawdown throttle", "Risk guardrails",
            cfg.equity_throttle_drawdown_pct > 0,
            f"Risk is cut while equity is {cfg.equity_throttle_drawdown_pct:g}% below its average."
            if cfg.equity_throttle_drawdown_pct > 0 else "Risk never scales with the equity curve.",
            "ENTAGON_EQUITY_THROTTLE_DRAWDOWN_PCT in .env.",
        ),
        _item(
            "reconciliation", "Broker reconciliation", "Risk guardrails", cfg.reconcile_on_pass,
            "Each pass compares desk positions with the broker."
            if cfg.reconcile_on_pass else "Broker differences are not checked.",
            "ENTAGON_RECONCILE_ON_PASS in .env.",
        ),
    ]

    on_count = sum(1 for item in items if item.on)
    return FeaturesOut(
        on_count=on_count,
        off_count=len(items) - on_count,
        items=items,
        generated_at=datetime.now(timezone.utc),
    )
