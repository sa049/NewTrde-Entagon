"""Phase 3: strategy registry, worker loop, decision log and kill switch."""

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

import pandas as pd
import pytest
from sqlalchemy import select

from entagon.db import get_session_factory
from entagon.errors import AppError
from entagon.models import Bot, Position, Trade, User
from entagon.schemas import STRATEGIES
from entagon.security import hash_token
from entagon.services import strategies, worker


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
def _bot_session(auth):
    token = auth["Authorization"].split()[1]
    session = get_session_factory()()
    try:
        user = session.scalar(select(User).where(User.token_hash == hash_token(token)))
        yield session, user
    finally:
        session.close()


def _enable_bot(client, auth, strategy: str = "breakout") -> None:
    response = client.patch(
        "/api/v1/bots/binance",
        headers=auth,
        json={"environment": "paper", "strategy": strategy, "enabled": True},
    )
    assert response.status_code == 200, response.text


def test_registry_covers_every_strategy_the_api_accepts():
    assert set(strategies.names()) == set(STRATEGIES)
    for name in strategies.names():
        spec = strategies.get(name)
        assert spec.min_bars > 0
        assert spec.symbols["crypto"] and spec.symbols["forex"]


def test_unknown_strategy_is_rejected_with_the_list():
    with pytest.raises(AppError) as caught:
        strategies.get("martingale")
    assert caught.value.code == "strategy_unknown"
    assert "momentum" in caught.value.details["strategies"]


def test_breakout_signal_is_deterministic():
    frame = _frame()
    assert strategies.evaluate("breakout", frame) == strategies.evaluate("breakout", frame)
    assert strategies.evaluate("breakout", frame)[0] == "BUY"
    assert strategies.evaluate("breakout", _frame(last_close=97.0))[0] == "SELL"
    assert strategies.evaluate("breakout", _frame(last_close=100.0))[0] == "WAIT"


def test_delegated_and_manual_strategies_never_signal_a_trade():
    assert strategies.evaluate("ai_discretionary", _frame())[0] == "WAIT"
    assert strategies.evaluate("manual", _frame())[0] == "WAIT"


def test_protective_levels_are_on_the_right_side():
    spec = strategies.get("breakout")
    buy_sl, buy_tp = strategies.protective_levels(spec, "BUY", 100.0, 2.0)
    sell_sl, sell_tp = strategies.protective_levels(spec, "SELL", 100.0, 2.0)
    assert buy_sl < 100.0 < buy_tp
    assert sell_sl > 100.0 > sell_tp


def test_retries_back_off_then_succeed():
    calls = {"n": 0}
    slept: list[float] = []

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise OSError("network down")
        return 42

    assert worker.with_retries(flaky, sleep=slept.append) == 42
    assert calls["n"] == 3
    assert slept == [0.5, 1.0]


def test_retries_give_up_with_the_last_error():
    slept: list[float] = []
    with pytest.raises(OSError, match="still down"):
        worker.with_retries(
            lambda: (_ for _ in ()).throw(OSError("still down")), sleep=slept.append
        )
    assert slept == [0.5, 1.0]


def test_worker_opens_and_closes_a_paper_position(client, auth):
    fund = client.put(
        "/api/v1/balances",
        headers=auth,
        json=[{"platform_id": "binance", "environment": "paper", "currency": "USDT", "free": 10000}],
    )
    assert fund.status_code == 200, fund.text
    _enable_bot(client, auth)

    with _bot_session(auth) as (session, user):
        bot = session.scalar(
            select(Bot).where(Bot.user_id == user.id, Bot.platform_id == "binance")
        )
        frame = _frame()
        candles = lambda symbol, timeframe, bars: frame  # noqa: E731

        opened = worker.run_bot(
            session, bot, price_source=lambda symbol: 101.0, candle_source=candles
        )
        assert opened["errors"] == []
        assert opened["orders"] == 2, opened["skipped"]  # BTC/USDT and ETH/USDT both broke out
        positions = session.scalars(
            select(Position).where(Position.user_id == user.id, Position.status == "open")
        ).all()
        assert len(positions) == 2
        for position in positions:
            assert position.sl_price is not None
            assert position.tp_price is not None
            assert float(position.sl_price) < float(position.entry_price)
            assert float(position.tp_price) > float(position.entry_price)
            assert position.strategy == "breakout"

        session.refresh(bot)
        closed = worker.run_bot(
            session,
            bot,
            price_source=lambda symbol: 130.0,
            candle_source=lambda symbol, timeframe, bars: _frame(last_close=100.0),
        )
        assert closed["closed"] == 2  # paper stops/targets are the worker's job
        assert closed["orders"] == 0  # channel still intact: nothing to enter
        trades = session.scalars(select(Trade).where(Trade.user_id == user.id)).all()
        assert len(trades) == 2
        assert all(float(trade.realized_pnl) > 0 for trade in trades)


def test_worker_does_not_simulate_broker_positions(client, auth):
    _enable_bot(client, auth)
    with _bot_session(auth) as (session, user):
        position = Position(
            user_id=user.id,
            platform_id="binance",
            environment="testnet",
            symbol="BTC/USDT",
            side="long",
            quantity=Decimal("1"),
            entry_price=Decimal("100"),
            mark_price=Decimal("100"),
            sl_price=Decimal("95"),
            tp_price=Decimal("110"),
            strategy="manual",
            status="open",
            opened_at=datetime.now(timezone.utc),
        )
        session.add(position)
        session.commit()

        events = worker.mark_and_manage(session, user, "binance", "testnet", "BTC/USDT", 90.0)
        session.refresh(position)
        assert position.status == "open"  # the broker owns the stop on testnet/live
        assert [event["status"] for event in events] == ["stop_loss"]


def test_kill_switch_stops_every_bot_and_the_worker(client, auth):
    _enable_bot(client, auth)
    with _bot_session(auth) as (session, user):
        assert (
            worker.run_once(session, user=user, price_source=lambda symbol: 101.0)["bots"] == 1
        )

        response = client.post("/api/v1/bots/kill", headers=auth, json={})
        assert response.status_code == 200, response.text
        assert response.json() == {"status": "killed", "disabled": 1, "remaining_enabled": 0}

        session.expire_all()
        assert (
            worker.run_once(session, user=user, price_source=lambda symbol: 101.0)["bots"] == 0
        )
        bot = session.scalar(select(Bot).where(Bot.user_id == user.id))
        assert bot.enabled is False and bot.ai_enabled is False


def test_worker_uses_the_configured_crypto_market(client, auth, monkeypatch):
    from types import SimpleNamespace

    fund = client.put(
        "/api/v1/balances",
        headers=auth,
        json=[{"platform_id": "binance", "environment": "paper", "currency": "USDT", "free": 10000}],
    )
    assert fund.status_code == 200, fund.text
    _enable_bot(client, auth)
    settings = SimpleNamespace(
        crypto_market="swap",
        risk_per_trade_pct=0.5,
        min_risk_reward=1.5,
        max_open_positions=3,
        ml_min_confidence=0.6,
        reconcile_on_pass=False,
    )
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    seen: dict[str, list[str]] = {"price": [], "candles": []}

    def price(platform_id, symbol, market="spot"):
        seen["price"].append(market)
        return 101.0

    def candles(platform_id, symbol, timeframe, limit=500, market="spot"):
        seen["candles"].append(market)
        return _frame()

    monkeypatch.setattr(worker.data_fetcher, "fetch_last_price", price)
    monkeypatch.setattr(worker.data_fetcher, "fetch_live_candles", candles)

    with _bot_session(auth) as (session, user):
        bot = session.scalar(
            select(Bot).where(Bot.user_id == user.id, Bot.platform_id == "binance")
        )
        summary = worker.run_bot(session, bot)
        assert summary["errors"] == []
        assert summary["orders"] == 2
    assert set(seen["price"]) == {"swap"}, seen
    assert set(seen["candles"]) == {"swap"}, seen


def test_strategy_registry_endpoint(client, auth):
    response = client.get("/api/v1/strategies", headers=auth)
    assert response.status_code == 200, response.text
    names = [row["name"] for row in response.json()]
    assert set(names) == set(STRATEGIES)
    assert client.get("/api/v1/strategies").status_code == 401


def test_worker_spends_one_decision_per_candle(client, auth, monkeypatch):
    fund = client.put(
        "/api/v1/balances",
        headers=auth,
        json=[{"platform_id": "binance", "environment": "paper", "currency": "USDT", "free": 10000}],
    )
    assert fund.status_code == 200, fund.text
    _enable_bot(client, auth, strategy="ai_discretionary")

    calls: list[str] = []

    def fake_analyze(db, user, platform_id, symbol, **kwargs):
        calls.append(symbol)
        assert kwargs["gate"] is True  # the loop never pays for a weak signal
        assert kwargs["candles"] is not None  # the frame is synced once by the worker
        return {
            "gated": True,
            "executed": False,
            "decision": {"action": "WAIT"},
            "risk_problems": [],
        }

    monkeypatch.setattr(worker.brain_service, "analyze", fake_analyze)

    with _bot_session(auth) as (session, user):
        bot = session.scalar(
            select(Bot).where(Bot.user_id == user.id, Bot.platform_id == "binance")
        )
        assert bot.strategy == "ai_discretionary"
        frame = _frame()
        source = lambda symbol, timeframe, bars: frame  # noqa: E731

        first = worker.run_bot(session, bot, price_source=lambda symbol: 101.0, candle_source=source)
        assert first["errors"] == []
        assert len(calls) == 2  # BTC/USDT and ETH/USDT, one pass each
        assert any("confidence floor" in row for row in first["skipped"])

        again = worker.run_bot(session, bot, price_source=lambda symbol: 101.0, candle_source=source)
        assert again["errors"] == []
        assert len(calls) == 2  # same candle: no second ML + LLM round
        assert sum("no new candle" in row for row in again["skipped"]) == 2

        newer = _frame(bars=141)
        worker.run_bot(
            session,
            bot,
            price_source=lambda symbol: 101.0,
            candle_source=lambda symbol, timeframe, bars: newer,
        )
        assert len(calls) == 4  # a new candle opened: decide again
        wait = worker._seconds_to_next_candle(session)
        assert wait is not None and 0.0 <= wait <= 3600.0  # an hourly bot's next boundary


def test_paused_account_skips_symbols_instead_of_erroring(client, auth, monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace

    fund = client.put(
        "/api/v1/balances",
        headers=auth,
        json=[{"platform_id": "binance", "environment": "paper", "currency": "USDT", "free": 1000}],
    )
    assert fund.status_code == 200, fund.text
    _enable_bot(client, auth)

    until = datetime.now(timezone.utc) + timedelta(hours=6)
    monkeypatch.setattr(
        worker.brain_service,
        "active_pause",
        lambda *args, **kwargs: SimpleNamespace(paused_until=until),
    )

    def no_candles(*args, **kwargs):
        raise AssertionError("a paused account must not analyse candles")

    with _bot_session(auth) as (session, user):
        bot = session.scalar(
            select(Bot).where(Bot.user_id == user.id, Bot.platform_id == "binance")
        )
        summary = worker.run_bot(
            session, bot, price_source=lambda symbol: 101.0, candle_source=no_candles
        )

    assert summary["errors"] == []
    assert summary["orders"] == 0
    assert len(summary["skipped"]) == 2
    assert all("paused until" in line for line in summary["skipped"])


def test_shadow_mode_is_settable_and_reported(client, auth):
    patched = client.patch("/api/v1/bots/binance", headers=auth, json={"shadow": True})
    assert patched.status_code == 200, patched.text
    assert patched.json()["shadow"] is True
    listed = client.get("/api/v1/bots", headers=auth).json()
    row = next(bot for bot in listed if bot["platform_id"] == "binance")
    assert row["shadow"] is True
