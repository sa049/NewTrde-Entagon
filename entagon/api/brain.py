from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from entagon.config import get_settings
from entagon.db import get_db
from entagon.deps import get_current_user
from entagon.models import User
from entagon.schemas import (
    BrainAnalyzeIn,
    BrainAnalyzeOut,
    BrainRunOut,
    BrainTrainIn,
    BrainTrainOut,
    GuardrailsOut,
)
from entagon.services import brain as brain_service

router = APIRouter(prefix="/brain", tags=["brain"])


@router.post("/analyze", response_model=BrainAnalyzeOut)
def analyze(
    payload: BrainAnalyzeIn,
    execute: bool | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Run the hybrid brain once: XGBoost probability, LLM risk manager, risk gate, optional order."""
    should_execute = payload.execute if execute is None else execute
    if should_execute and not payload.execute and not get_settings().auto_execute:
        should_execute = True  # explicit query executed: the caller opted in
    result = brain_service.analyze(
        db,
        user,
        platform_id=payload.platform_id,
        symbol=payload.symbol,
        timeframe=payload.timeframe,
        environment=payload.environment,
        bars=payload.bars,
        execute=should_execute,
        gate=payload.gate,
    )
    return result


@router.post("/train", response_model=BrainTrainOut)
def train(
    payload: BrainTrainIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Scrape several years of keyless candles, fit on the oldest 80%, score the newest 20% out of
    sample, and only persist the model when it beats the naive baselines."""
    return brain_service.train(
        db,
        user,
        platform_id=payload.platform_id,
        symbol=payload.symbol,
        timeframe=payload.timeframe,
        years=payload.years,
        horizon=payload.horizon,
        market="futures/um" if payload.market == "futures" else "spot",
    )


@router.get("/guardrails", response_model=GuardrailsOut)
def guardrails(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The hardcoded safety rules in force, plus any daily-drawdown pause."""
    payload = brain_service.guard_payload()
    payload["pauses"] = [
        {
            "platform_id": row.platform_id,
            "environment": row.environment,
            "paused_until": row.paused_until,
            "loss_pct": float(row.loss_pct),
            "reason": row.reason,
        }
        for row in brain_service.list_pauses(db, user)
    ]
    return payload


@router.get("/runs", response_model=list[BrainRunOut])
def runs(
    limit: int = Query(default=20, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = brain_service.recent_runs(db, user, limit=limit)
    return [
        {
            "id": row.id,
            "platform_id": row.platform_id,
            "environment": row.environment,
            "symbol": row.symbol,
            "timeframe": row.timeframe,
            "provider": row.provider,
            "model": row.model,
            "prompt_version": row.prompt_version,
            "prompt_hash": row.prompt_hash,
            "action": row.action,
            "status": row.status,
            "error": row.error,
            "ml": row.ml,
            "response": row.response,
            "prompt_tokens": row.prompt_tokens,
            "completion_tokens": row.completion_tokens,
            "cost_usd": float(row.cost_usd),
            "latency_ms": row.latency_ms,
            "executed": row.executed,
            "order": row.order,
            "created_at": row.created_at,
        }
        for row in rows
    ]
