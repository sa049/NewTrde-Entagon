import json
from urllib.parse import urlparse

import httpx
import pytest

from entagon.services import news as news_service

RSS_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>{host}</title>
    <item>
      <title>Market update from {host}</title>
      <link>https://{host}/news/1</link>
      <description>&lt;p&gt;First story body&lt;/p&gt;</description>
      <pubDate>Mon, 24 Nov 2025 10:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Second story from {host}</title>
      <link>https://{host}/news/2</link>
      <description>Second body</description>
      <pubDate>Mon, 24 Nov 2025 11:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""


def test_parse_feed_reads_rss_items():
    feed = news_service.Feed("Test", "https://www.coindesk.com/rss")
    items = news_service.parse_feed(RSS_TEMPLATE.format(host="www.coindesk.com"), feed)
    assert len(items) == 2
    assert items[0]["title"] == "Market update from www.coindesk.com"
    assert items[0]["summary"] == "First story body"
    assert items[0]["url"].startswith("https://www.coindesk.com/news/1")


def test_parse_feed_rejects_malformed_xml():
    feed = news_service.Feed("Test", "https://www.coindesk.com/rss")
    with pytest.raises(ValueError):
        news_service.parse_feed("<rss><channel>", feed)


def test_news_sync_inserts_then_dedupes(client, auth, monkeypatch):
    def fake_fetch(url: str) -> str:
        host = urlparse(url).netloc
        if host == "www.coindesk.com":
            raise httpx.ConnectTimeout("blocked host")
        return RSS_TEMPLATE.format(host=host)

    monkeypatch.setattr(news_service, "HTTP_FETCHER", fake_fetch)

    first = client.post("/api/v1/news/sync", headers=auth)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["inserted"] == 6
    by_source = {row["source"]: row for row in body["sources"]}
    assert by_source["CoinDesk"]["error"].startswith("ConnectTimeout")
    assert by_source["Cointelegraph"]["inserted"] == 2

    second = client.post("/api/v1/news/sync", headers=auth).json()
    assert second["inserted"] == 0

    listing = client.get("/api/v1/news?limit=4", headers=auth).json()
    assert len(listing["items"]) == 4
    assert listing["next_cursor"]

    binance_only = client.get("/api/v1/news?platform_id=binance", headers=auth).json()
    assert binance_only["items"]
    assert all(row["platform_id"] == "binance" for row in binance_only["items"])

    general = client.get("/api/v1/news?platform_id=general", headers=auth).json()
    assert general["items"]
    assert all(row["platform_id"] is None for row in general["items"])


def test_news_sources_are_listed(client, auth):
    sources = client.get("/api/v1/news/sources", headers=auth).json()
    names = {row["name"] for row in sources}
    assert "CoinDesk" in names
    assert all(row["url"].startswith("https://") for row in sources)


def test_bot_toggle_rules(client, auth):
    bots = client.get("/api/v1/bots", headers=auth).json()
    assert len(bots) >= 5
    assert all(bot["enabled"] is False for bot in bots)

    enabled = client.patch("/api/v1/bots/binance", headers=auth, json={"enabled": True})
    assert enabled.status_code == 200
    assert enabled.json()["enabled"] is True

    switched = client.patch("/api/v1/bots/binance", headers=auth, json={"environment": "live"})
    assert switched.status_code == 409
    assert switched.json()["error"]["code"] == "bot_running"

    no_credential = client.patch(
        "/api/v1/bots/exness", headers=auth, json={"environment": "live"}
    )
    assert no_credential.status_code == 200
    blocked = client.patch("/api/v1/bots/exness", headers=auth, json={"enabled": True})
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "credential_required"

    ai_blocked = client.patch("/api/v1/bots/binance", headers=auth, json={"ai_enabled": True})
    assert ai_blocked.status_code == 409
    assert ai_blocked.json()["error"]["code"] == "ai_key_required"

    client.put(
        "/api/v1/settings",
        headers=auth,
        json={"ai_provider": "openai", "ai_model": "gpt-4o-mini", "ai_api_key": "sk-test-12345678"},
    )
    ai_enabled = client.patch("/api/v1/bots/binance", headers=auth, json={"ai_enabled": True})
    assert ai_enabled.status_code == 200
    assert ai_enabled.json()["ai_enabled"] is True

    bad_strategy = client.patch(
        "/api/v1/bots/binance", headers=auth, json={"strategy": "martingale"}
    )
    assert bad_strategy.status_code == 422


def test_settings_mask_the_ai_key(client, auth):
    initial = client.get("/api/v1/settings", headers=auth).json()
    assert initial["ai_key_set"] is False
    assert initial["ai_provider"] == "openai"

    updated = client.put(
        "/api/v1/settings",
        headers=auth,
        json={"ai_provider": "anthropic", "ai_model": "claude-sonnet-5", "ai_api_key": "secret-key-9876"},
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["ai_provider"] == "anthropic"
    assert body["ai_key_set"] is True
    assert body["ai_key_hint"] == "****9876"
    assert "secret-key-9876" not in updated.text

    persisted = client.get("/api/v1/settings", headers=auth).json()
    assert persisted["ai_model"] == "claude-sonnet-5"

    key_only = client.put("/api/v1/settings", headers=auth, json={"ai_api_key": "another-key-1234"})
    assert key_only.json()["ai_key_hint"] == "****1234"
    assert key_only.json()["ai_model"] == "claude-sonnet-5"


def test_sse_overview_stream(client, auth):
    client.put(
        "/api/v1/balances",
        headers=auth,
        json=[
            {
                "platform_id": "binance",
                "environment": "paper",
                "currency": "USDT",
                "free": 100,
                "equity": 100,
            }
        ],
    )
    with client.stream("GET", "/api/v1/stream/overview?ticks=1", headers=auth) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = []
        for line in response.iter_lines():
            lines.append(line)
            if len(lines) >= 4:
                break
    text = "\n".join(lines)
    assert "event: overview" in text
    data_line = next(line for line in lines if line.startswith("data: "))
    payload = json.loads(data_line[len("data: ") :])
    assert payload["balances_total"] == 100.0
    assert isinstance(payload["platforms"][0], dict)
    assert payload["platforms"][0]["platform_id"] == "binance"
    assert isinstance(payload["generated_at"], str)


def test_sentiment_line_caches_for_the_ttl_and_keeps_platforms_apart(client):
    from datetime import datetime, timedelta, timezone

    from entagon.db import get_session_factory
    from entagon.models import NewsItem

    news_service._SENTIMENT_CACHE.clear()
    now = datetime.now(timezone.utc)
    session = get_session_factory()()
    try:
        session.add_all(
            [
                NewsItem(
                    title="Bitcoin rally surges to a record high",
                    url="https://example.com/btc",
                    source="Test",
                    published_at=now - timedelta(hours=1),
                ),
                NewsItem(
                    title="Gold plunges as the dollar crashes",
                    url="https://example.com/xau",
                    source="Test",
                    platform_id="exness",
                    published_at=now - timedelta(hours=1),
                ),
            ]
        )
        session.commit()

        first = news_service.sentiment_line(session, "binance", now)
        assert first["cached"] is False
        assert first["bullish"] >= 1
        assert first["headlines"] == 1  # the exness-only headline stays out of a crypto line

        second = news_service.sentiment_line(session, "binance", now)
        assert second["cached"] is True
        assert second["score"] == first["score"]

        forex = news_service.sentiment_line(session, "exness", now)
        assert forex["cached"] is False
        assert forex["bearish"] >= 1
        assert forex["headlines"] == 2
    finally:
        news_service._SENTIMENT_CACHE.clear()
        session.close()
