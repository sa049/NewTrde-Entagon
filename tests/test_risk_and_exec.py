from decimal import Decimal

import pytest

from entagon.errors import AppError
from entagon.ml import risk_and_exec
from entagon.ml.llm_brain import Decision


def _decision(action="BUY", symbol="XAUUSD", sl=2680.0, tp=2715.0):
    return Decision(action=action, symbol=symbol, sl_price=sl, tp_price=tp, reason="test setup")


XAU_SPEC = {
    "volume_min": 0.01,
    "volume_max": 100.0,
    "volume_step": 0.01,
    "trade_contract_size": 100.0,
}


def test_market_kind_treats_unknown_platforms_as_brokers():
    assert risk_and_exec.market_kind("crypto") == risk_and_exec.CRYPTO
    assert risk_and_exec.market_kind("forex") == risk_and_exec.FOREX
    assert risk_and_exec.market_kind(None) == risk_and_exec.FOREX


def test_forex_plan_sizes_lots_against_the_contract_size():
    plan = risk_and_exec.plan(
        kind=risk_and_exec.FOREX, symbol="XAUUSD", decision=_decision(),
        price=2685.5, equity=10000, risk_pct=0.5, spec=XAU_SPEC,
    )
    # 50 USD of risk over 5.5 USD * 100 oz = 0.09 lots, floored to the 0.01 step
    assert plan.side == "buy"
    assert plan.quantity == Decimal("0.09")
    assert plan.contract_size == 100.0


def test_crypto_plan_sizes_coins_without_a_broker_spec():
    plan = risk_and_exec.plan(
        kind=risk_and_exec.CRYPTO, symbol="BTC/USDT",
        decision=_decision(symbol="BTC/USDT", sl=66000.0, tp=69000.0),
        price=67500, equity=10000, risk_pct=0.5,
    )
    # 50 USD of risk over a 1500 USD stop distance
    assert float(plan.quantity) == pytest.approx(50 / 1500)


def test_plan_refuses_a_decision_without_a_stop():
    with pytest.raises(AppError) as caught:
        risk_and_exec.plan(
            kind=risk_and_exec.FOREX, symbol="XAUUSD",
            decision=_decision(sl=0.0), price=2685.5, equity=10000, risk_pct=0.5,
            spec=XAU_SPEC,
        )
    assert caught.value.code == "stop_loss_required"


def test_plan_says_so_when_there_is_no_balance():
    with pytest.raises(AppError) as caught:
        risk_and_exec.plan(
            kind=risk_and_exec.CRYPTO, symbol="BTC/USDT",
            decision=_decision(symbol="BTC/USDT", sl=66000.0, tp=69000.0),
            price=67500, equity=0, risk_pct=0.5,
        )
    assert caught.value.code == "no_balance"


def test_paper_execution_fills_without_a_broker():
    plan = risk_and_exec.plan(
        kind=risk_and_exec.FOREX, symbol="XAUUSD", decision=_decision(),
        price=2685.5, equity=10000, risk_pct=0.5,
    )
    fill = risk_and_exec.execute(plan)
    assert fill["simulated"] is True and fill["status"] == "filled"
    assert fill["amount"] == float(plan.quantity)


class FakeMT5:
    def __init__(self):
        self.sent = []

    def call(self, method, **params):
        if method == "initialize":
            return True
        if method == "symbol_info":
            return {"digits": 2, "point": 0.01, "trade_stops_level": 30, **XAU_SPEC}
        if method == "symbol_info_tick":
            return {"bid": 2685.3, "ask": 2685.5}
        if method == "order_send":
            self.sent.append(params["request"])
            return {"retcode": 10009, "order": 1, "deal": 2,
                    "volume": params["request"]["volume"], "price": params["request"]["price"]}
        raise AssertionError(f"unexpected MT5 call {method}")


def test_forex_execution_sends_stop_and_target_to_mt5():
    client = FakeMT5()
    plan = risk_and_exec.plan(
        kind=risk_and_exec.FOREX, symbol="XAUUSD",
        decision=_decision(sl=2670.0, tp=2715.0),
        price=2685.5, equity=10000, risk_pct=0.5, spec=XAU_SPEC,
    )
    result = risk_and_exec.execute(plan, environment="live", mt5_client=client)
    assert result["status"] == "filled"
    request = client.sent[0]
    # 50 USD of risk over 15.5 USD * 100 oz = 0.03 lots
    assert request["volume"] == 0.03
    assert request["sl"] == 2670.0 and request["tp"] == 2715.0
