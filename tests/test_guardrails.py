"""The three hardcoded safety rules, tested directly against their module.

These must hold no matter what settings, the database or the LLM say: 1% max risk per
trade, a 3% daily loss pause until the next UTC day, and never an order without a stop.
"""

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from entagon.ml import risk, risk_manager
from entagon.ml.llm_brain import Decision


def test_guardrail_constants_are_the_published_numbers():
    assert risk_manager.GUARDRAILS.max_risk_per_trade_pct == 1.0
    assert risk_manager.GUARDRAILS.daily_drawdown_limit_pct == 3.0
    assert risk_manager.GUARDRAILS.require_stop_loss is True
    risk_manager.assert_intact()


def test_tampering_with_the_frozen_block_fails_loudly(monkeypatch):
    monkeypatch.setattr(risk_manager, "GUARDRAILS", risk_manager.Guardrails(max_risk_per_trade_pct=5.0))
    with pytest.raises(RuntimeError, match="risk per trade above 1%"):
        risk_manager.assert_intact()
    with pytest.raises(RuntimeError, match="guardrail version"):
        risk_manager.assert_intact(version="safety-0")


@pytest.mark.parametrize("requested", [2.0, 1.5, 100.0, 1.0001])
def test_risk_above_one_percent_is_clamped(requested):
    assert risk_manager.clamp_risk_pct(requested) == 1.0


@pytest.mark.parametrize("requested", [1.0, 0.5, 0.25])
def test_risk_below_the_ceiling_is_kept(requested):
    assert risk_manager.clamp_risk_pct(requested) == requested


@pytest.mark.parametrize("requested", [None, 0, -1, float("nan"), float("inf"), "abc"])
def test_invalid_risk_shrinks_to_zero(requested):
    assert risk_manager.clamp_risk_pct(requested) == 0.0


def test_settings_cannot_raise_the_hard_limits():
    hostile = SimpleNamespace(
        risk_per_trade_pct=25.0,
        min_risk_reward=1.5,
        max_open_positions=99,
        daily_loss_limit_pct=50.0,
        ml_min_confidence=0.6,
    )
    limits = risk.RiskLimits.from_settings(hostile)
    assert limits.risk_per_trade_pct == 1.0
    assert limits.daily_loss_limit_pct == 3.0


def test_position_size_ignores_a_budget_above_one_percent():
    capped = risk.position_size(equity=10000, risk_pct=1.0, entry=100, stop=98)
    oversized = risk.position_size(equity=10000, risk_pct=50.0, entry=100, stop=98)
    assert oversized == capped
    assert float(capped) == pytest.approx(50.0)


def _decision(action="BUY", sl=98.0, tp=106.0) -> Decision:
    return Decision(action=action, symbol="BTC/USDT", sl_price=sl, tp_price=tp, reason="unit test")


def _problems(decision, price=100.0, equity=10000.0, realized_today=0.0):
    probability_up = 0.75 if decision.action != "SELL" else 0.25
    return risk.validate_decision(
        decision,
        symbol="BTC/USDT",
        price=price,
        atr=1.0,
        probability_up=probability_up,
        equity=equity,
        open_positions=0,
        open_same_symbol=[],
        realized_today=realized_today,
        limits=risk.RiskLimits(),
    )


def test_missing_stop_loss_is_rejected():
    problems = _problems(_decision(sl=0.0))
    assert problems
    assert any("Mandatory stop loss" in problem for problem in problems)


def test_stop_loss_on_the_wrong_side_is_rejected():
    assert any("BUY needs sl_price < price" in p for p in _problems(_decision(action="BUY", sl=101.0)))
    assert any(
        "SELL needs sl_price > price" in p
        for p in _problems(_decision(action="SELL", sl=99.0, tp=95.0))
    )


def test_valid_stop_loss_passes_the_gate():
    assert _problems(_decision()) == []
    assert _problems(_decision(action="SELL", sl=102.0, tp=94.0)) == []


def test_daily_loss_of_three_percent_blocks_new_trades():
    assert risk_manager.drawdown_breached(10000, -300.0) is True
    assert risk_manager.drawdown_breached(10000, -299.0) is False
    assert risk_manager.drawdown_breached(10000, 250.0) is False
    assert risk_manager.drawdown_breached(0, -500.0) is False
    problems = _problems(_decision(), realized_today=-350.0)
    assert any("hard limit" in problem for problem in problems)


def test_pause_lasts_until_next_utc_midnight():
    now = datetime(2026, 11, 29, 22, 15, tzinfo=timezone.utc)
    assert risk_manager.next_utc_midnight(now) == datetime(2026, 11, 30, tzinfo=timezone.utc)
    assert risk_manager.next_utc_midnight(now).date() == date(2026, 11, 30)
    assert "sleeps until the next UTC midnight" in risk_manager.drawdown_reason(10000, -400.0)


def test_describe_reports_rules_as_immutable():
    payload = risk_manager.describe()
    assert payload["editable_at_runtime"] is False
    assert payload["source"] == "entagon/ml/risk_manager.py"
    assert payload["max_risk_per_trade_pct"] == 1.0
    assert payload["daily_drawdown_limit_pct"] == 3.0
