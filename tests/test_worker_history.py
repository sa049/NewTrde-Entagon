"""Worker history and the market-feed probe: both read and write real rows, no stubs shipped."""

from contextlib import contextmanager

import pandas as pd
import pytest
from sqlalchemy import select

from entagon.db import get_session_factory
from entagon.errors import AppError
from entagon.models import Bot, User
from entagon.security import hash_token
from entagon.services import worker


def _frame(last_close: float = 101.0, bars: int = 140) -> pd.DataFrame:
    rows = []
    for index in range(bars):
        close = 100.0 if index < bars - 1 else last_close
        rows.append(
            {
                "timestamp": 1_700_000_000_000 + index * 3_600_000,
                "open": close - 0.2,
                "high": close + 0.5,
                "low": close - 0.6,
                "close": close,
                "volume": 10.0,
            }
        )
    return pd.DataFrame(rows)


@contextmanager
def _session(auth):
    token = auth["Authorization"].split()[1]
    session = get_session_factory()()
    try:
        yield session, session.scalar(select(User).where(User.token_hash == hash_token(token)))
    finally:
        session.close()


def _priced_bot(client, auth) -> None:
    fund = client.put(
        "/api/v1/balances",
        headers=auth,
        json=[{"platform_id": "binance", "environment": "paper", "currency": "USDT", "free": 10000}],
    )
    assert fund.status_code == 200, fund.text
    armed = client.patch(
        "/api/v1/bots/binance",
        headers=auth,
        json={"environment": "paper", "strategy": "breakout", "enabled": True},
    )
    assert armed.status_code == 200, armed.text


# ------------------------------------------------------------------ feed probe


def test_market_test_reads_a_crypto_feed(client, auth, monkeypatch):
    seen: list[tuple[str, str, str]] = []

    def price(platform_id, symbol, market="spot"):
        seen.append((platform_id, symbol, market))
        return 64000.0

    monkeypatch.setattr("entagon.api.platforms.data_fetcher.fetch_last_price", price)
    response = client.post("/api/v1/platforms/market-test?kind=crypto", headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["kind"] == "crypto"
    assert body["symbol"] == "BTC/USDT"
    assert body["price"] == 64000.0
    assert body["latency_ms"] >= 0
    assert body["error"] is None
    assert seen and seen[0][2] == "spot"


def test_market_test_reports_a_forex_failure_instead_of_raising(client, auth, monkeypatch):
    def broken(*args, **kwargs):
        raise AppError("mt5_login_failed", "MT5 terminal is not running.", 503)

    monkeypatch.setattr("entagon.api.platforms.data_fetcher.fetch_last_price", broken)
    response = client.post("/api/v1/platforms/market-test?kind=forex", headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert body["kind"] == "forex"
    assert body["symbol"] == "XAUUSD"
    assert body["error"] == "MT5 terminal is not running."


def test_market_test_follows_the_platform_kind(client, auth, monkeypatch):
    monkeypatch.setattr(
        "entagon.api.platforms.data_fetcher.fetch_last_price",
        lambda platform_id, symbol, market="spot": 1.25,
    )
    response = client.post("/api/v1/platforms/market-test?platform_id=oanda", headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["platform_id"], body["kind"], body["symbol"]) == ("oanda", "forex", "XAUUSD")
    assert body["price"] == 1.25


def test_market_test_needs_a_token(client):
    assert client.post("/api/v1/platforms/market-test?kind=crypto").status_code == 401


def test_market_test_rejects_an_unknown_kind(client, auth):
    assert client.post("/api/v1/platforms/market-test?kind=stocks", headers=auth).status_code == 422


# ------------------------------------------------------------------ history


def test_worker_pass_is_recorded_and_listed(client, auth, monkeypatch):
    _priced_bot(client, auth)
    monkeypatch.setattr(
        worker.data_fetcher,
        "fetch_live_candles",
        lambda platform_id, symbol, timeframe, limit=500, market="spot": _frame(),
    )
    with _session(auth) as (session, user):
        result = worker.run_once(session, user=user, price_source=lambda symbol: 101.0)
        assert result["bots"] == 1
        assert result["trigger"] == "loop"

    runs = client.get("/api/v1/worker/runs", headers=auth)
    assert runs.status_code == 200, runs.text
    rows = runs.json()
    assert len(rows) == 1
    row = rows[0]
    assert row["trigger"] == "loop"
    assert row["bots"] == 1
    assert row["orders"] == 2
    assert row["errors"] == []
    assert row["summaries"][0]["platform_id"] == "binance"
    assert row["summaries"][0]["strategy"] == "breakout"
    assert row["duration_ms"] >= 0


def test_worker_status_explains_an_idle_desk(client, auth):
    response = client.get("/api/v1/worker/status", headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["last_pass"] is None
    assert body["recent"] is False
    assert body["enabled_bots"] == 0
    assert body["ai_bots"] == 0
    assert body["next_candle_seconds"] is None
    assert "No bot is armed" in body["hint"]


def test_worker_status_reports_the_last_pass_and_next_candle(client, auth, monkeypatch):
    _priced_bot(client, auth)
    monkeypatch.setattr(worker.data_fetcher, "seconds_until_next_candle", lambda timeframe: 640.0)
    with _session(auth) as (session, user):
        worker.run_once(session, user=user, price_source=lambda symbol: 101.0)

    body = client.get("/api/v1/worker/status", headers=auth).json()
    assert body["enabled_bots"] == 1
    assert body["recent"] is True
    assert body["last_pass"]["bots"] == 1
    assert body["next_candle_seconds"] == 640.0
    assert body["last_pass_age_seconds"] is not None


def test_run_one_pass_by_hand_records_a_manual_pass(client, auth, monkeypatch):
    _priced_bot(client, auth)
    monkeypatch.setattr(
        worker.data_fetcher,
        "fetch_last_price",
        lambda platform_id, symbol, market="spot": 101.0,
    )
    monkeypatch.setattr(
        worker.data_fetcher,
        "fetch_live_candles",
        lambda platform_id, symbol, timeframe, limit=500, market="spot": _frame(),
    )

    response = client.post("/api/v1/worker/run", headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["trigger"] == "manual"
    assert body["bots"] == 1
    assert body["orders"] == 2
    assert body["errors"] == []

    rows = client.get("/api/v1/worker/runs", headers=auth).json()
    assert [row["id"] for row in rows] == [body["id"]]

    with _session(auth) as (session, user):
        bot = session.scalar(select(Bot).where(Bot.user_id == user.id))
        assert bot.enabled is True  # a manual pass does not flip switches


def test_history_does_not_leak_another_operators_passes(client, auth):
    from entagon.db import get_session_factory as factory
    from entagon.models import WorkerRun
    from entagon.security import new_token

    from datetime import datetime, timezone

    with factory()() as session:
        other = User(
            email="elsewhere@example.com",
            display_name="Other",
            token_hash=hash_token(new_token()),
        )
        session.add(other)
        session.flush()
        session.add(
            WorkerRun(
                user_id=other.id,
                trigger="loop",
                started_at=datetime.now(timezone.utc),
                finished_at=datetime.now(timezone.utc),
                duration_ms=5,
                bots=3,
                orders=0,
                closed=0,
                errors=[],
                summaries=[],
            )
        )
        session.commit()

    assert client.get("/api/v1/worker/runs", headers=auth).json() == []
    assert client.get("/api/v1/worker/status", headers=auth).json()["last_pass"] is None


def test_worker_endpoints_need_a_token(client):
    assert client.get("/api/v1/worker/status").status_code == 401
    assert client.get("/api/v1/worker/runs").status_code == 401
    assert client.post("/api/v1/worker/run").status_code == 401
