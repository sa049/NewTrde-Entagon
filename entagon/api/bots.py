from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from entagon.api.serializers import bot_out
from entagon.db import get_db
from entagon.deps import get_current_user, get_user_settings
from entagon.errors import AppError
from entagon.models import Bot, Platform, User
from entagon.schemas import BotKillOut, BotOut, BotPatch
from entagon.services import strategies
from entagon.services.trading import require_credential, require_platform

router = APIRouter(prefix="/bots", tags=["bots"])


def _get_or_create(db: Session, user: User, platform_id: str) -> Bot:
    row = db.scalar(select(Bot).where(Bot.user_id == user.id, Bot.platform_id == platform_id))
    if row is None:
        row = Bot(user_id=user.id, platform_id=platform_id)
        db.add(row)
        db.flush()
    return row


@router.get("", response_model=list[BotOut])
def list_bots(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    platforms = db.scalars(select(Platform).order_by(Platform.sort_order)).all()
    existing = {
        bot.platform_id: bot
        for bot in db.scalars(select(Bot).where(Bot.user_id == user.id)).all()
    }
    items: list[BotOut] = []
    for platform in platforms:
        bot = existing.get(platform.id)
        if bot is not None:
            items.append(bot_out(bot))
        else:
            items.append(
                BotOut(
                    platform_id=platform.id,
                    environment="paper",
                    enabled=False,
                    ai_enabled=False,
                    strategy="momentum",
                )
            )
    return items


@router.patch("/{platform_id}", response_model=BotOut)
def update_bot(
    platform_id: str,
    payload: BotPatch,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_platform(db, platform_id)
    bot = _get_or_create(db, user, platform_id)

    environment = payload.environment or bot.environment
    enabled = payload.enabled if payload.enabled is not None else bot.enabled
    ai_enabled = payload.ai_enabled if payload.ai_enabled is not None else bot.ai_enabled

    if environment != bot.environment:
        if bot.enabled:
            raise AppError(
                "bot_running",
                "Turn the bot off before switching its environment.",
                409,
            )
        bot.environment = environment

    if enabled and not bot.enabled:
        require_credential(db, user, platform_id, environment)
    if ai_enabled and not bot.ai_enabled:
        settings = get_user_settings(db, user.id)
        if not settings.ai_api_key_enc:
            raise AppError(
                "ai_key_required",
                "Add an AI API key in settings before enabling AI EA trading.",
                409,
            )

    bot.enabled = enabled
    bot.ai_enabled = ai_enabled
    if payload.shadow is not None:
        bot.shadow = payload.shadow
    if payload.strategy is not None:
        strategies.get(payload.strategy)  # validates against the registry, not just the Literal
        bot.strategy = payload.strategy
    db.commit()
    db.refresh(bot)
    return bot_out(bot)


@router.post("/kill", response_model=BotKillOut)
def kill_switch(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """One call stops every bot: trading off and the AI EA off, on every platform."""
    bots = db.scalars(select(Bot).where(Bot.user_id == user.id)).all()
    disabled = 0
    for bot in bots:
        if bot.enabled or bot.ai_enabled:
            disabled += 1
        bot.enabled = False
        bot.ai_enabled = False
    db.commit()
    return BotKillOut(disabled=disabled, remaining_enabled=0)
