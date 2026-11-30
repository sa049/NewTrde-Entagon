import numpy as np
import pandas as pd
import pytest

from entagon.errors import AppError
from entagon.ml import llm_brain
from entagon.ml.llm_brain import Decision, LLMResult
from entagon.services import brain as brain_service


def _candles(rows: int = 400) -> pd.DataFrame:
    index = pd.date_range("2025-01-01", periods=rows, freq="h", tz="UTC")
    steps = np.arange(rows, dtype=float)
    close = pd.Series(100 + 0.01 * steps + np.sin(steps / 11), index=index)
    return pd.DataFrame(
        {
            "open": close.shift(1).fillna(close.iloc[0]),
            "high": close + 0.4,
            "low": close - 0.4,
            "close": close,
            "volume": 500 + 20 * np.cos(steps / 5),
        }
    )


ML_RESULT = {
    "probability_up": 0.76,
    "probability_down": 0.24,
    "bar_time": "2025-01-17T07:00:00+00:00",
    "close": 104.2,
    "features": {
        "ret_1": 0.001,
        "ret_24": 0.01,
        "rsi_14": 61.0,
        "atr_pct": 0.008,
        "adx_14": 26.0,
        "bb_percent_b": 0.62,
        "macd_hist_pct": 0.0004,
        "volume_z": 0.3,
    },
    "model_version": "abc123",
    "model_metrics": {"holdout": {"auc": 0.57}},
    "horizon": 5,
    "trained_at": "2025-01-01T00:00:00+00:00",
}


class StubBrain:
    provider = "stub"
    model = "stub-1"

    def __init__(self, decision: Decision | None = None, error: AppError | None = None) -> None:
        self.decision = decision
        self.error = error
        self.calls = 0

    def decide(self, context, limits=None):
        self.calls += 1
        if self.error:
            raise self.error
        assert context["ml"]["probability_up"] >= 0
        return self.decision, LLMResult(
            text=self.decision.model_dump_json(),
            provider=self.provider,
            model=self.model,
            prompt_tokens=850,
            completion_tokens=70,
            cost_usd=0.0002,
            latency_ms=410,
        )


@pytest.fixture
def stubs(monkeypatch):
    monkeypatch.setattr(brain_service.data_fetcher, "fetch_live_candles", lambda *a, **k: _candles())
    monkeypatch.setattr(brain_service.ml_engine, "run_prediction", lambda *a, **k: dict(ML_RESULT))

    def install(decision: Decision | None = None, error: AppError | None = None) -> StubBrain:
        stub = StubBrain(decision=decision, error=error)
        monkeypatch.setattr(brain_service, "_brain", lambda db, user: (stub, None))
        return stub

    return install


def _fund(client, auth):
    response = client.put(
        "/api/v1/balances",
        headers=auth,
        json=[{"platform_id": "binance", "environment": "paper", "currency": "USDT", "free": 10000}],
    )
    assert response.status_code == 200, response.text


def _analyze(client, auth, **overrides):
    body = {
        "platform_id": "binance",
        "symbol": "BTC/USDT",
        "timeframe": "1h",
        "environment": "paper",
        "bars": 400,
        "execute": False,
    }
    body.update(overrides)
    return client.post("/api/v1/brain/analyze", headers=auth, json=body)


def test_analyze_waits_and_records_a_trace(client, auth, stubs):
    stubs(Decision(action="WAIT", symbol="BTC/USDT", sl_price=0, tp_price=0,
                   reason="Spread wide, no edge."))
    response = _analyze(client, auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"]["action"] == "WAIT"
    assert body["executed"] is False
    assert body["order"] is None
    assert body["usage"]["prompt_tokens"] == 850
    assert body["ml"]["probability_up"] == 0.76

    runs = client.get("/api/v1/brain/runs", headers=auth).json()
    assert len(runs) == 1
    trace = runs[0]
    assert trace["status"] == "ok"
    assert trace["prompt_version"] == llm_brain.PROMPT_VERSION
    assert trace["response"]["decision"]["action"] == "WAIT"
    assert trace["cost_usd"] == pytest.approx(0.0002)


def test_analyze_executes_paper_trade_with_risk_gate(client, auth, stubs):
    _fund(client, auth)
    stubs(Decision(action="BUY", symbol="BTC/USDT", sl_price=102.0, tp_price=108.0,
                   reason="P(up)=0.76, stop 2.7 ATR, R:R 3.0."))
    response = _analyze(client, auth, execute=True)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is True
    assert body["risk_problems"] == []
    order = body["order"]
    assert order["status"] == "filled"
    assert order["side"] == "buy"
    # risk 0.5% of 10000 = 50 over a 2.2 stop -> 22.7 units
    assert order["quantity"] == pytest.approx(22.7272727, rel=1e-4)

    positions = client.get("/api/v1/positions?status=open", headers=auth).json()
    items = positions["items"] if isinstance(positions, dict) else positions
    assert any(item["strategy"] == "xgb_llm_hybrid" for item in items)
    runs = client.get("/api/v1/brain/runs", headers=auth).json()
    assert runs[0]["executed"] is True
    assert runs[0]["order"]["status"] == "filled"


def test_fill_is_written_to_the_ledger_and_reported_to_telegram(client, auth, stubs, monkeypatch):
    _fund(client, auth)
    stubs(Decision(action="BUY", symbol="BTC/USDT", sl_price=102.0, tp_price=108.0,
                   reason="P(up)=0.76, stop 2.7 ATR, R:R 3.0."))
    ledger: list[dict] = []
    reports: list[dict] = []

    def fake_append(entry, **kwargs):
        ledger.append(entry)
        return "/tmp/trade_history.csv"

    def fake_notify(entry, **kwargs):
        reports.append(entry)
        return {"status": "sent", "detail": "telegram"}

    monkeypatch.setattr(brain_service.trade_history, "append_trade", fake_append)
    monkeypatch.setattr(brain_service.notifier, "notify_trade", fake_notify)

    body = _analyze(client, auth, execute=True).json()
    assert body["executed"] is True
    assert body["order"]["trade_history"] == "/tmp/trade_history.csv"
    assert body["order"]["notification"] == {"status": "sent", "detail": "telegram"}
    assert len(ledger) == 1 and ledger[0] == reports[0]
    fill = ledger[0]
    assert fill["symbol"] == "BTC/USDT" and fill["side"] == "buy" and fill["timeframe"] == "1h"
    assert fill["entry_price"] == pytest.approx(104.2)
    assert fill["sl_price"] == 102.0 and fill["tp_price"] == 108.0
    assert fill["risk_pct"] == 0.5 and fill["equity"] == 10000.0
    assert fill["reason"].startswith("P(up)=0.76")  # the model's own words reach the report
    assert fill["provider"] == "stub" and fill["model"] == "stub-1"
    assert fill["protection"]


def test_ledger_failure_never_cancels_a_filled_order(client, auth, stubs, monkeypatch):
    _fund(client, auth)
    stubs(Decision(action="BUY", symbol="BTC/USDT", sl_price=102.0, tp_price=108.0,
                   reason="P(up)=0.76, stop 2.7 ATR, R:R 3.0."))

    def broken(entry, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(brain_service.trade_history, "append_trade", broken)
    monkeypatch.setattr(
        brain_service.notifier, "notify_trade", lambda entry, **kwargs: {"status": "skipped"}
    )
    body = _analyze(client, auth, execute=True).json()
    assert body["executed"] is True
    assert body["order"]["status"] == "filled"
    assert body["order"]["trade_history"] == "failed: OSError"


def test_low_probability_blocks_execution(client, auth, stubs, monkeypatch):
    _fund(client, auth)
    weak = dict(ML_RESULT, probability_up=0.52, probability_down=0.48)
    monkeypatch.setattr(brain_service.ml_engine, "run_prediction", lambda *a, **k: dict(weak))
    stubs(Decision(action="BUY", symbol="BTC/USDT", sl_price=102.0, tp_price=108.0,
                   reason="P(up)=0.52, weak edge."))
    response = _analyze(client, auth, execute=True)
    assert response.status_code == 200
    body = response.json()
    assert body["executed"] is False
    assert any("below the" in problem for problem in body["risk_problems"])
    runs = client.get("/api/v1/brain/runs", headers=auth).json()
    assert runs[0]["status"] == "rejected"


def test_direction_model_confidence_follows_the_proposed_side(client, auth, stubs, monkeypatch):
    _fund(client, auth)
    bearish = dict(ML_RESULT, probability_up=0.30, probability_down=0.70)
    monkeypatch.setattr(brain_service.ml_engine, "run_prediction", lambda *a, **k: dict(bearish))
    stubs(Decision(action="BUY", symbol="BTC/USDT", sl_price=102.0, tp_price=108.0,
                   reason="Bought while the model leaned 70% down."))
    response = _analyze(client, auth, execute=True)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is False
    assert any("below the" in problem for problem in body["risk_problems"])


def test_gated_weak_signal_skips_the_llm_entirely(client, auth, stubs, monkeypatch):
    _fund(client, auth)
    weak = dict(ML_RESULT, probability_up=0.52, probability_down=0.48)
    monkeypatch.setattr(brain_service.ml_engine, "run_prediction", lambda *a, **k: dict(weak))
    stub = stubs(Decision(action="BUY", symbol="BTC/USDT", sl_price=102.0, tp_price=108.0,
                          reason="P(up)=0.52, weak edge."))
    response = _analyze(client, auth, execute=True, gate=True)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["gated"] is True
    assert body["executed"] is False
    assert body["decision"]["action"] == "WAIT"
    assert "below the" in body["decision"]["reason"]
    assert body["usage"]["prompt_tokens"] == 0 and body["usage"]["cost_usd"] == 0
    assert stub.calls == 0  # no provider request was made

    trace = client.get("/api/v1/brain/runs", headers=auth).json()[0]
    assert trace["status"] == "gated"
    assert trace["prompt_hash"] is None
    assert trace["response"]["llm_skipped"] is True
    assert trace["ml"]["probability_up"] == 0.52


def test_ungated_weak_signal_still_asks_the_llm(client, auth, stubs, monkeypatch):
    _fund(client, auth)
    weak = dict(ML_RESULT, probability_up=0.52, probability_down=0.48)
    monkeypatch.setattr(brain_service.ml_engine, "run_prediction", lambda *a, **k: dict(weak))
    stub = stubs(Decision(action="WAIT", symbol="BTC/USDT", sl_price=0.0, tp_price=0.0,
                          reason="P(up)=0.52, no structure edge."))
    body = _analyze(client, auth, execute=True).json()
    assert body["gated"] is False
    assert stub.calls == 1
    assert client.get("/api/v1/brain/runs", headers=auth).json()[0]["status"] == "ok"


def test_llm_failure_is_traced_and_returns_error(client, auth, stubs):
    stubs(error=AppError("llm_rate_limited", "The provider is rate limiting.", 503))
    response = _analyze(client, auth)
    assert response.status_code == 503
    runs = client.get("/api/v1/brain/runs", headers=auth).json()
    assert runs[0]["status"] == "error"
    assert "llm_rate_limited" in runs[0]["error"]


def test_live_environment_requires_credentials(client, auth, stubs):
    stubs(Decision(action="WAIT", symbol="BTC/USDT", sl_price=0, tp_price=0, reason="No edge on this report."))
    response = _analyze(client, auth, environment="live")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "credential_required"


def test_invalid_environment_and_platform(client, auth, stubs):
    stubs(Decision(action="WAIT", symbol="BTC/USDT", sl_price=0, tp_price=0, reason="No edge on this report."))
    assert _analyze(client, auth, environment="demo").status_code == 422
    assert _analyze(client, auth, platform_id="nowhere").status_code == 404
    assert _analyze(client, auth, bars=10).status_code == 422
    assert _analyze(client, auth, timeframe="3h").status_code == 422


def test_analyze_requires_auth(client):
    response = client.post(
        "/api/v1/brain/analyze",
        json={"platform_id": "binance", "symbol": "BTC/USDT"},
    )
    assert response.status_code == 401


def _record_loss(auth, pnl: float, platform_id: str = "binance", environment: str = "paper") -> None:
    from datetime import datetime, timezone
    from decimal import Decimal

    from sqlalchemy import select

    from entagon.db import get_session_factory
    from entagon.models import Trade, User
    from entagon.security import hash_token

    token = auth["Authorization"].split()[1]
    now = datetime.now(timezone.utc)
    with get_session_factory()() as session:
        user = session.scalar(select(User).where(User.token_hash == hash_token(token)))
        assert user is not None
        session.add(
            Trade(
                user_id=user.id,
                platform_id=platform_id,
                environment=environment,
                symbol="BTC/USDT",
                side="long",
                quantity=Decimal("1"),
                entry_price=Decimal("100"),
                exit_price=Decimal("99"),
                realized_pnl=Decimal(str(pnl)),
                strategy="manual",
                opened_at=now,
                closed_at=now,
            )
        )
        session.commit()


def test_three_percent_daily_loss_pauses_the_bot_until_tomorrow(client, auth, stubs):
    _fund(client, auth)
    stub = stubs(Decision(action="BUY", symbol="BTC/USDT", sl_price=102.0, tp_price=108.0,
                          reason="P(up)=0.76, stop 2.7 ATR."))
    _record_loss(auth, -350.0)  # 3.5% of 10,000 equity

    response = _analyze(client, auth, execute=True)
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "daily_drawdown_pause"
    assert error["details"]["limit_pct"] == 3.0
    assert error["details"]["paused_until"].endswith("T00:00:00+00:00")
    assert stub.calls == 0  # slept before spending an LLM call and before any order

    positions = client.get("/api/v1/positions?status=open", headers=auth).json()
    items = positions["items"] if isinstance(positions, dict) else positions
    assert items == []

    guardrails = client.get("/api/v1/brain/guardrails", headers=auth).json()
    assert guardrails["daily_drawdown_limit_pct"] == 3.0
    assert guardrails["max_risk_per_trade_pct"] == 1.0
    assert [p["platform_id"] for p in guardrails["pauses"]] == ["binance"]


def test_loss_below_three_percent_keeps_trading(client, auth, stubs):
    _fund(client, auth)
    stubs(Decision(action="BUY", symbol="BTC/USDT", sl_price=102.0, tp_price=108.0,
                   reason="P(up)=0.76, stop 2.7 ATR."))
    _record_loss(auth, -250.0)  # 2.5%
    response = _analyze(client, auth, execute=True)
    assert response.status_code == 200, response.text
    assert response.json()["executed"] is True
    assert client.get("/api/v1/brain/guardrails", headers=auth).json()["pauses"] == []


def test_decision_without_stop_loss_is_never_executed(client, auth, stubs):
    _fund(client, auth)
    stubs(Decision(action="BUY", symbol="BTC/USDT", sl_price=0.0, tp_price=108.0,
                   reason="No stop, just vibes."))
    response = _analyze(client, auth, execute=True)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["executed"] is False
    assert body["order"] is None
    assert any("Mandatory stop loss" in problem for problem in body["risk_problems"])
    positions = client.get("/api/v1/positions?status=open", headers=auth).json()
    items = positions["items"] if isinstance(positions, dict) else positions
    assert items == []
    assert client.get("/api/v1/brain/runs", headers=auth).json()[0]["status"] == "rejected"


def test_guardrails_endpoint_requires_auth(client):
    assert client.get("/api/v1/brain/guardrails").status_code == 401


def test_decision_log_carries_a_prompt_hash(client, auth, stubs):
    stubs(
        Decision(
            action="WAIT",
            symbol="BTC/USDT",
            sl_price=0.0,
            tp_price=0.0,
            reason="Probability below the floor, stand aside.",
        )
    )
    response = client.post(
        "/api/v1/brain/analyze",
        headers=auth,
        json={"platform_id": "binance", "symbol": "BTC/USDT", "environment": "paper"},
    )
    assert response.status_code == 200, response.text
    run = client.get("/api/v1/brain/runs", headers=auth).json()[0]
    assert len(run["prompt_hash"]) == 64
    assert all(char in "0123456789abcdef" for char in run["prompt_hash"])


def test_missing_model_autotrains_then_analyses(client, auth, stubs, monkeypatch):
    _fund(client, auth)
    stubs(Decision(action="WAIT", symbol="BTC/USDT", sl_price=0.0, tp_price=0.0, reason="No setup."))
    predictions = []

    def predict(*_args, **_kwargs):
        predictions.append(1)
        if len(predictions) == 1:
            raise AppError("model_missing", "No trained model for BTC/USDT 1h.", 409)
        return dict(ML_RESULT)

    trained = []
    monkeypatch.setattr(brain_service.ml_engine, "run_prediction", predict)
    monkeypatch.setattr(brain_service.data_fetcher, "fetch_history", lambda *a, **k: _candles(500))

    def train(*_args, **_kwargs):
        trained.append(1)
        return {"shipped": True}

    monkeypatch.setattr(brain_service.ml_engine, "train_model", train)
    brain_service._AUTOTRAIN_FAILED.clear()

    response = _analyze(client, auth)

    assert response.status_code == 200, response.text
    assert trained == [1]
    assert len(predictions) == 2
    assert response.json()["ml"]["probability_up"] == 0.76


def test_missing_model_falls_back_to_llm_only(client, auth, stubs, monkeypatch):
    _fund(client, auth)
    stub = stubs(Decision(action="WAIT", symbol="BTC/USDT", sl_price=0.0, tp_price=0.0, reason="Standing aside."))

    class LlmOnly(StubBrain):
        def decide(self, context, limits=None):
            self.calls += 1
            assert context["ml"] is None
            assert limits["min_confidence"] is None
            return self.decision, LLMResult(
                text=self.decision.model_dump_json(),
                provider=self.provider,
                model=self.model,
                prompt_tokens=850,
                completion_tokens=70,
                cost_usd=0.0002,
                latency_ms=410,
            )

    llm_only = LlmOnly(decision=stub.decision)
    monkeypatch.setattr(brain_service, "_brain", lambda db, user: (llm_only, None))

    def missing(*_args, **_kwargs):
        raise AppError("model_missing", "No trained model for BTC/USDT 1h.", 409)

    def broken_train(*_args, **_kwargs):
        raise RuntimeError("exchange down")

    monkeypatch.setattr(brain_service.ml_engine, "run_prediction", missing)
    monkeypatch.setattr(brain_service.data_fetcher, "fetch_history", lambda *a, **k: _candles(500))
    monkeypatch.setattr(brain_service.ml_engine, "train_model", broken_train)
    brain_service._AUTOTRAIN_FAILED.clear()

    response = _analyze(client, auth)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ml"] is None
    assert "Auto-train" in body["ml_note"]
    assert llm_only.calls == 1
    brain_service._AUTOTRAIN_FAILED.clear()


def test_forex_open_notional_counts_the_contract_size(client, auth, monkeypatch):
    from datetime import datetime, timezone
    from decimal import Decimal

    from sqlalchemy import select

    from entagon.db import get_session_factory
    from entagon.models import Position, User
    from entagon.security import hash_token

    token = auth["Authorization"].split()[1]
    monkeypatch.setattr(
        brain_service.risk_and_exec,
        "forex_spec",
        lambda *args, **kwargs: {"trade_contract_size": 100_000.0},
    )
    session = get_session_factory()()
    try:
        user = session.scalar(select(User).where(User.token_hash == hash_token(token)))
        session.add(
            Position(
                user_id=user.id,
                platform_id="exness",
                environment="live",
                symbol="EURUSD",
                side="long",
                quantity=Decimal("0.10"),
                entry_price=Decimal("1.10"),
                mark_price=Decimal("1.10"),
                opened_at=datetime.now(timezone.utc),
            )
        )
        session.commit()
        details = brain_service._open_position_details(session, user, "exness", "live")
    finally:
        session.close()
    assert details == [
        {"symbol": "EURUSD", "side": "buy", "notional": pytest.approx(11_000.0)}
    ]
