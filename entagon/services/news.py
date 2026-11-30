"""News ingestion from public RSS/Atom feeds.

Only feeds on the allowlist are fetched (SSRF guard). A failing feed is reported in the
sync result and never breaks the other sources.
"""

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from entagon.config import get_settings
from entagon.models import NewsItem

ALLOWED_NEWS_HOSTS = {
    "www.coindesk.com",
    "cointelegraph.com",
    "www.binance.com",
    "www.forexlive.com",
    "www.fxstreet.com",
    "www.investing.com",
    "www.exness.com",
}

_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    platform_id: str | None = None


FEEDS: tuple[Feed, ...] = (
    Feed("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    Feed("Cointelegraph", "https://cointelegraph.com/rss"),
    Feed("Binance Announcements", "https://www.binance.com/en/support/announcement/rss", "binance"),
    Feed("ForexLive", "https://www.forexlive.com/feed/news"),
)


def _extract_text(element: ET.Element | None) -> str:
    if element is None:
        return ""
    text = "".join(element.itertext())
    return html.unescape(_TAG_RE.sub("", text)).strip()


def _parse_date(value: str | None) -> datetime:
    if value:
        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            parsed = None
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def parse_feed(xml_text: str, feed: Feed) -> list[dict[str, Any]]:
    """Parse RSS 2.0 or Atom into news rows. Raises ValueError on malformed XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"malformed feed: {exc}") from exc

    items: list[dict[str, Any]] = []
    for item in root.iter():
        tag = item.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        link = ""
        for child in item:
            child_tag = child.tag.rsplit("}", 1)[-1]
            if child_tag == "link":
                link = (child.get("href") or _extract_text(child)).strip()
            elif child_tag in fields:
                continue
            else:
                fields[child_tag] = _extract_text(child)
        link = link or fields.get("guid", "")
        title = fields.get("title", "")
        if not title or not link.startswith(("http://", "https://")):
            continue
        summary = fields.get("description", "") or fields.get("summary", "") or fields.get("content")
        published = (
            fields.get("pubDate")
            or fields.get("published")
            or fields.get("updated")
            or fields.get("dc:date")
        )
        items.append(
            {
                "platform_id": feed.platform_id,
                "source": feed.name,
                "title": title[:400],
                "url": link[:600],
                "summary": (summary or None) and summary[:2000],
                "published_at": _parse_date(published),
            }
        )
    return items


def _http_get(url: str) -> str:
    settings = get_settings()
    with httpx.Client(
        timeout=settings.news_timeout_seconds, follow_redirects=True, headers={"User-Agent": "Entagon/0.1"}
    ) as client:
        response = client.get(url)
        response.raise_for_status()
        return response.text


# Replaced in tests to avoid real network calls.
HTTP_FETCHER = _http_get


def allowed_hosts() -> set[str]:
    extra = {h.strip().lower() for h in get_settings().news_extra_hosts.split(",") if h.strip()}
    return ALLOWED_NEWS_HOSTS | extra


def sync_news(db: Session) -> dict[str, Any]:
    host_allowlist = allowed_hosts()
    results: list[dict[str, Any]] = []
    total_inserted = 0

    for feed in FEEDS:
        host = urlparse(feed.url).hostname or ""
        if host not in host_allowlist:
            results.append(
                {
                    "source": feed.name,
                    "url": feed.url,
                    "fetched": 0,
                    "inserted": 0,
                    "error": f"host_not_allowed:{host}",
                }
            )
            continue
        try:
            rows = parse_feed(HTTP_FETCHER(feed.url), feed)
        except Exception as exc:  # noqa: BLE001 - report per feed, keep going
            results.append(
                {
                    "source": feed.name,
                    "url": feed.url,
                    "fetched": 0,
                    "inserted": 0,
                    "error": f"{type(exc).__name__}: {exc}"[:300],
                }
            )
            continue

        inserted = 0
        if rows:
            statement = insert(NewsItem).values(rows)
            statement = statement.on_conflict_do_nothing(index_elements=[NewsItem.url]).returning(
                NewsItem.id
            )
            inserted = len(db.execute(statement).fetchall())
            db.commit()
        total_inserted += inserted
        results.append(
            {
                "source": feed.name,
                "url": feed.url,
                "fetched": len(rows),
                "inserted": inserted,
                "error": None,
            }
        )

    return {"sources": results, "inserted": total_inserted}


def list_sources() -> list[dict[str, Any]]:
    return [{"name": f.name, "platform_id": f.platform_id, "url": f.url} for f in FEEDS]


# Headline sentiment is a cheap keyword tally, not a model call: it answers "are the last
# 24 hours tilted bullish or bearish" for the prompt in a fixed number of tokens.
_BULLISH = (
    "surge", "rally", "soar", "record high", "breakout", "bullish", "gain", "jump", "inflow",
    "adopt", "approval", "upgrade", "beats", "rebound", "bid", "buy",
)
_BEARISH = (
    "plunge", "crash", "slump", "sell-off", "selloff", "bearish", "drop", "fall", "outflow",
    "hack", "ban", "lawsuit", "downgrade", "misses", "liquidation", "fear", "warning", "probe",
)
_SENTIMENT_TTL = 300.0
_SENTIMENT_CACHE: dict[str | None, tuple[float, dict[str, Any]]] = {}


def _score_title(title: str) -> int:
    text = title.lower()
    bull = sum(1 for word in _BULLISH if word in text)
    bear = sum(1 for word in _BEARISH if word in text)
    if bull == bear:
        return 0
    return 1 if bull > bear else -1


def sentiment_line(db: Session, platform_id: str | None, now: datetime | None = None) -> dict[str, Any]:
    """Tilted-bullish/bearish tally over the last 24h of headlines, cached for 5 minutes.

    The cache is per platform, so a worker pass that analyses several symbols clones the same
    line instead of re-reading the table, and no model tokens are spent on it.
    """
    import time as _time

    current = now or datetime.now(timezone.utc)
    cached = _SENTIMENT_CACHE.get(platform_id)
    if cached and _time.monotonic() - cached[0] < _SENTIMENT_TTL:
        return {**cached[1], "cached": True}

    since = current - timedelta(hours=24)
    query = (
        select(NewsItem.title)
        .where(NewsItem.published_at >= since)
        .order_by(NewsItem.published_at.desc())
        .limit(40)
    )
    if platform_id is not None:
        query = query.where(
            (NewsItem.platform_id == platform_id) | (NewsItem.platform_id.is_(None))
        )
    titles = db.scalars(query).all()
    scores = [_score_title(title) for title in titles if isinstance(title, str)]
    bullish = sum(1 for s in scores if s > 0)
    bearish = sum(1 for s in scores if s < 0)
    total = len(scores)
    line = {
        "window_hours": 24,
        "headlines": total,
        "bullish": bullish,
        "bearish": bearish,
        "score": round((bullish - bearish) / total, 3) if total else 0.0,
        "label": "bullish" if bullish > bearish else ("bearish" if bearish > bullish else "mixed"),
        "as_of": current.isoformat(),
        "cached": False,
    }
    _SENTIMENT_CACHE[platform_id] = (_time.monotonic(), line)
    return line
