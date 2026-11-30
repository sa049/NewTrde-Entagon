from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from entagon.db import get_db
from entagon.deps import get_current_user
from entagon.models import User
from entagon.schemas import Environment, SummaryOut
from entagon.services.summaries import build_summary
from entagon.utils import day_bounds, month_bounds

router = APIRouter(prefix="/summaries", tags=["summaries"])


@router.get("/daily", response_model=SummaryOut)
def daily_summary(
    day: date | None = Query(default=None, alias="date"),
    environment: Environment | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    target = day or date.today()
    start, end = day_bounds(target)
    return build_summary(db, user, start, end, "daily", environment)


@router.get("/monthly", response_model=SummaryOut)
def monthly_summary(
    month: str | None = Query(default=None, description="YYYY-MM, defaults to current month"),
    environment: Environment | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from entagon.errors import AppError

    if month:
        try:
            year, month_number = (int(part) for part in month.split("-", 1))
            if not 1 <= month_number <= 12:
                raise ValueError
        except ValueError as exc:
            raise AppError("invalid_month", "month must look like YYYY-MM.", 422) from exc
    else:
        today = date.today()
        year, month_number = today.year, today.month
    start, end = month_bounds(year, month_number)
    return build_summary(db, user, start, end, "monthly", environment)
