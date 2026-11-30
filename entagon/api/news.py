from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from entagon.api.serializers import news_out
from entagon.db import get_db
from entagon.deps import get_current_user, pagination_limit
from entagon.models import NewsItem, User
from entagon.schemas import NewsOut, NewsSource, NewsSyncResult, Page
from entagon.services import news as news_service
from entagon.utils import decode_cursor, encode_cursor

router = APIRouter(prefix="/news", tags=["news"])


@router.get("", response_model=Page[NewsOut])
def list_news(
    platform_id: str | None = Query(default=None),
    source: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Depends(pagination_limit),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    statement = select(NewsItem)
    if platform_id == "general":
        statement = statement.where(NewsItem.platform_id.is_(None))
    elif platform_id:
        statement = statement.where(NewsItem.platform_id == platform_id)
    if source:
        statement = statement.where(NewsItem.source == source)
    if cursor:
        ts, row_id = decode_cursor(cursor)
        statement = statement.where(
            or_(NewsItem.published_at < ts, and_(NewsItem.published_at == ts, NewsItem.id < row_id))
        )
    rows = db.scalars(
        statement.order_by(NewsItem.published_at.desc(), NewsItem.id.desc()).limit(limit + 1)
    ).all()
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor(rows[-1].published_at, rows[-1].id)
    return Page[NewsOut](
        items=[news_out(row) for row in rows], next_cursor=next_cursor, limit=limit
    )


@router.get("/sources", response_model=list[NewsSource])
def list_sources(user: User = Depends(get_current_user)):
    return [NewsSource(**source) for source in news_service.list_sources()]


@router.post("/sync", response_model=NewsSyncResult)
def sync_news(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Fetch every configured feed once. Slow/broken feeds are reported per source."""
    result = news_service.sync_news(db)
    return NewsSyncResult(**result)
