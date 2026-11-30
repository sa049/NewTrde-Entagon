import json
from decimal import Decimal

import httpx
import pytest

from entagon.errors import AppError
from entagon.ml import data_fetcher, executor_crypto, executor_mt5
from entagon.ml.executor_crypto import CryptoExecutor, CryptoOrder, paper_fill
from entagon.ml.executor_mt5 import MT5Executor, MT5Order


class FakeMT5:
    """Stands in for the MetaTrader5 module / bridge during tests."""

    def __init__(self, retcode: int = 10009, stops_level: int = 30, point: float = 0.01):
        self.retcode = retcode
        self.stops_level = stops_level
        self.point = point
        self.sent: list[dict] = []
        self.calls: list[str] = []

    def call(self, method, **params):
        self.calls.append(method)
        if method == "initialize":
            return True
        if method == "symbol_info":
            return {
                "digits": 2,
                "point": self.point,
                "volume_min": 0.01,
                "volume_max": 100.0,
                "volume_step": 0.01,
                "trade_stops_level": self.stops_level,
                "trade_freeze_level": 0,
            }
        if method == "symbol_info_tick":
            return {"bid": 2685.3, "ask": 2685.5}
        if method == "order_send":
            self.sent.append(params["request"])
            return {
                "retcode": self.retcode,
                "order": 5551,
                "deal": 7771,
                "volume": params["request"]["volume"],
                "price": params["request"]["price"],
                "comment": "done" if self.retcode == 10009 else "invalid stops",
            }
        if method == "last_error":
            return (10016, "Invalid stops")
        raise AssertionError(f"unexpected MT5 call {method}")


def test_mt5_order_carries_stop_and_target():
    client = FakeMT5()
    executor = MT5Executor(client=client, environment="live")
    result = executor.place(
        MT5Order(symbol="XAUUSD", side="buy", quantity=Decimal("0.37"), entry_price=2685.5,
                 sl_price=2670.0, tp_price=2715.0)
    )
    assert result["status"] == "filled"
    request = client.sent[0]
    assert request["action"] == executor_mt5.TRADE_ACTION_DEAL
    assert request["type"] == executor_mt5.ORDER_TYPE_BUY
    assert request["volume"] == 0.37
    assert request["sl"] == 2670.0 and request["tp"] == 2715.0
    assert request["price"] == 2685.5
    assert request["magic"] == executor_mt5.MAGIC


def test_mt5_sell_uses_bid_and_rounds_volume_to_step():
    client = FakeMT5()
    executor = MT5Executor(client=client)
    executor.place(
        MT5Order(symbol="XAUUSD", side="sell", quantity=Decimal("0.457"), entry_price=0,
                 sl_price=2690.0, tp_price=2600.0)
    )
    request = client.sent[0]
    assert request["type"] == executor_mt5.ORDER_TYPE_SELL
    assert request["price"] == 2685.3
    assert request["volume"] == 0.45


def test_mt5_rejects_stop_inside_broker_level():
    client = FakeMT5(stops_level=3000, point=0.01)  # 30.00 USD minimum distance
    executor = MT5Executor(client=client)
    with pytest.raises(AppError) as exc:
        executor.place(
            MT5Order(symbol="XAUUSD", side="buy", quantity=Decimal("0.1"), entry_price=0,
                     sl_price=2670.0, tp_price=2715.0)
        )
    assert exc.value.code == "stop_too_close"
    assert client.sent == []


def test_mt5_rejection_is_reported():
    client = FakeMT5(retcode=10016)
    executor = MT5Executor(client=client)
    with pytest.raises(AppError) as exc:
        executor.place(
            MT5Order(symbol="XAUUSD", side="buy", quantity=Decimal("0.1"), entry_price=0,
                     sl_price=2670.0, tp_price=2715.0)
        )
    assert exc.value.code == "order_rejected"
    assert "10016" in exc.value.message


def test_mt5_volume_below_minimum_is_rejected():
    client = FakeMT5()
    executor = MT5Executor(client=client)
    with pytest.raises(AppError) as exc:
        executor.place(
            MT5Order(symbol="XAUUSD", side="buy", quantity=Decimal("0.004"), entry_price=0,
                     sl_price=2670.0, tp_price=2715.0)
        )
    assert exc.value.code == "order_size_invalid"


def test_mt5_bridge_call_posts_method_and_returns_result():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content.decode()
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"result": [{"time": 1, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "tick_volume": 10}]})

    client = data_fetcher.MT5Client(url="http://bridge:8001/", token="secret", transport=httpx.MockTransport(handler))
    frame = data_fetcher.fetch_mt5_candles("XAUUSD", "1h", count=1, client=client)
    assert json.loads(seen["body"])["method"] == "copy_rates_from_pos"
    assert seen["auth"] == "Bearer secret"
    assert float(frame.iloc[-1]["close"]) == 1.5


def test_mt5_bridge_error_is_wrapped():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": "login failed"})

    client = data_fetcher.MT5Client(url="http://bridge/", transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc:
        client.call("initialize", login=1)
    assert exc.value.code == "mt5_error"


def test_paper_fill_estimates_fee():
    fill = paper_fill("BTC/USDT", "buy", Decimal("0.1"), 67000.0, 66000.0, 70000.0)
    assert fill["simulated"] is True
    assert fill["fee"] == pytest.approx(6700 * 0.0004)


class FakeExchange:
    def __init__(self):
        self.orders: list[dict] = []

    def amount_to_precision(self, symbol, amount):
        return f"{amount:.3f}"

    def price_to_precision(self, symbol, price):
        return f"{price:.2f}"

    def create_order(self, symbol, type, side, amount, price=None, params=None):
        self.orders.append({"symbol": symbol, "type": type, "side": side, "amount": amount,
                            "price": price, "params": params or {}})
        return {"id": f"order-{len(self.orders)}", "status": "closed"}


def test_crypto_spot_buy_attaches_conditional_protection():
    exchange = FakeExchange()
    executor = CryptoExecutor(exchange_id="binance", environment="live", market="spot")
    result = executor.place(
        CryptoOrder(exchange_id="binance", symbol="BTC/USDT", side="buy", quantity=Decimal("0.02"),
                    entry_price=67000.0, sl_price=66000.0, tp_price=70000.0),
        client=exchange,
    )
    assert result["status"] == "filled"
    types = [order["type"] for order in exchange.orders]
    assert types == ["market", "stop_loss_limit", "take_profit_limit"]
    assert exchange.orders[1]["params"]["stopPrice"] == 66000.0
    assert result["protection"]["status"] == "attached"


def test_crypto_spot_sell_is_refused_before_ordering():
    exchange = FakeExchange()
    executor = CryptoExecutor(exchange_id="binance", environment="live", market="spot")
    with pytest.raises(AppError) as exc:
        executor.place(
            CryptoOrder(exchange_id="binance", symbol="BTC/USDT", side="sell", quantity=Decimal("0.02"),
                        entry_price=67000.0, sl_price=68000.0, tp_price=63000.0),
            client=exchange,
        )
    assert exc.value.code == "short_unsupported"


def test_crypto_swap_uses_native_protection():
    exchange = FakeExchange()
    executor = CryptoExecutor(exchange_id="bybit", environment="live", market="swap")
    result = executor.place(
        CryptoOrder(exchange_id="bybit", symbol="BTC/USDT:USDT", side="sell", quantity=Decimal("0.02"),
                    entry_price=67000.0, sl_price=68000.0, tp_price=63000.0),
        client=exchange,
    )
    assert result["protection"]["mode"] == "native"
    assert exchange.orders[1]["type"] == "market"
    assert exchange.orders[1]["params"]["stopLoss"]["triggerPrice"] == 68000.0


def test_crypto_paper_environment_refuses_network_client():
    executor = CryptoExecutor(exchange_id="binance", environment="paper")
    with pytest.raises(AppError) as exc:
        executor._exchange()
    assert exc.value.code == "paper_no_exchange"
