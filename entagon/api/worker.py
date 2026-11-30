"""Worker API: what the loop did, and a way to run one pass by hand.

The history is written by the worker itself (`entagon.services.worker.run_once`), so a pass made
by the CLI loop, by `entagon worker --once` and by the button here all land in the same table.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from entagon.db import get_db
from entagon.deps import get_current_user
from entagon.models import Bot, User, WorkerRun
from entagon.schemas import WorkerPassOut, WorkerStatusOut
from entagon.services import worker

router = APIRouter(prefix="/worker", tags=["worker"])

RECENT_SECONDS = 300


def _pass_out(row: WorkerRun) -> WorkerPassOut:
    return WorkerPassOut(
        id=str(row.id),
        trigger=row.trigger,
        started_at=row.started_at,
        finished_at=row.finished_at,
        duration_ms=row.duration_ms,
        bots=row.bots,
        orders=row.orders,
        closed=row.closed,
        errors=row.errors or [],
        summaries=row.summaries or [],
    )


def _mine(user: User):
    return or_(WorkerRun.user_id == user.id, WorkerRun.user_id.is_(None))


@router.get("/runs", response_model=list[WorkerPassOut])
def list_runs(
    limit: int = Query(default=30, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = db.scalars(
        select(WorkerRun).where(_mine(user)).order_by(WorkerRun.started_at.desc()).limit(limit)
    )
    return [_pass_out(row) for row in rows]


@router.get("/status", response_model=WorkerStatusOut)
def status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    last = db.scalars(
        select(WorkerRun).where(_mine(user)).order_by(WorkerRun.started_at.desc()).limit(1)
    ).first()
    enabled = db.scalar(
        select(func.count()).select_from(Bot).where(Bot.user_id == user.id, Bot.enabled.is_(True))
    )
    ai_enabled = db.scalar(
        select(func.count())
        .select_from(Bot)
        .where(Bot.user_id == user.id, Bot.enabled.is_(True), Bot.ai_enabled.is_(True))
    )
    age = None
    if last is not None:
        age = max(0.0, (datetime.now(timezone.utc) - last.started_at).total_seconds())
    recent = age is not None and age <= RECENT_SECONDS
    if not enabled:
        hint = "No bot is armed. Pick a platform on Select Platform and switch its Bot on."
    elif recent:
        hint = "The worker is running: its last pass is fresh."
    elif last is None:
        hint = "No pass recorded yet. Start `entagon worker`, or press Run one pass."
    else:
        hint = (
            "The last pass is old, so the loop is probably not running. Start `entagon worker` "
            "(or run.bat, which opens it) to analyse every new candle."
        )
    return WorkerStatusOut(
        last_pass=_pass_out(last) if last is not None else None,
        last_pass_age_seconds=age,
        recent=recent,
        enabled_bots=int(enabled or 0),
        ai_bots=int(ai_enabled or 0),
        next_candle_seconds=worker.seconds_to_next_candle(db) if enabled else None,
        interval=worker.DEFAULT_INTERVAL,
        hint=hint,
    )


@router.post("/run", response_model=WorkerPassOut)
def run_now(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Run one pass for this operator's armed bots against the real feeds.

    Same code path as the loop, so guardrails, sizing and the brain apply unchanged; the pass
    is recorded like any other and returned.
    """
    result = worker.run_once(db, user=user, trigger="manual")
    row = db.scalars(
        select(WorkerRun).where(_mine(user)).order_by(WorkerRun.started_at.desc()).limit(1)
    ).first()
    if row is None:  # the history write failed; still answer with what the pass returned
        now = datetime.now(timezone.utc)
        return WorkerPassOut(
            id="",
            trigger="manual",
            started_at=now,
            finished_at=now,
            duration_ms=int(result.get("duration_ms", 0)),
            bots=int(result.get("bots", 0)),
            orders=int(result.get("orders", 0)),
            closed=int(result.get("closed", 0)),
            errors=result.get("errors", []),
            summaries=[worker._compact_summary(item) for item in result.get("summaries", [])],
        )
    return _pass_out(row)
