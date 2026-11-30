"""Order execution against MetaTrader 5 (Exness, OANDA ...) through the MT5 module or bridge.

A market deal is sent with the stop and target attached in the same request, so a filled
position is protected even if the process dies right after. Volume is clamped to the broker's
min/step and the stop distance is checked against the symbol's trade stops level before the
order leaves the bot.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from typing import Any

from entagon.errors import AppError
from entagon.ml import risk_manager
from entagon.ml.data_fetcher import MT5Client

TRADE_ACTION_DEAL = 1
ORDER_TYPE_BUY = 0
ORDER_TYPE_SELL = 1
ORDER_TIME_GTC = 0
ORDER_FILLING_FOK = 0
ORDER_FILLING_IOC = 1
ORDER_FILLING_RETURN = 2
TRADE_RETCODE_DONE = 10009
TRADE_RETCODE_PLACED = 10008
MAGIC = 20261129


@dataclass
class MT5Order:
    symbol: str
    side: str  # "buy" | "sell"
    quantity: Decimal
    entry_price: float
    sl_price: float
    tp_price: float
    comment: str = "entagon"
    deviation: int = 20


def _round_step(value: float, step: float, rounding=ROUND_DOWN) -> float:
    if not step:
        return value
    steps = Decimal(str(value / step)).to_integral_value(rounding=rounding)
    return float(steps * Decimal(str(step)))


class MT5Executor:
    def __init__(self, client: MT5Client | None = None, environment: str = "paper") -> None:
        self.client = client or MT5Client()
        self.environment = environment
        self._initialised = False

    def _ensure(self) -> None:
        if self._initialised:
            return
        from entagon.config import get_settings

        settings = get_settings()
        result = self.client.call(
            "initialize",
            login=settings.mt5_login,
            password=settings.mt5_password,
            server=settings.mt5_server,
            path=settings.mt5_path,
        )
        if result is False:
            raise AppError(
                "mt5_login_failed",
                "MetaTrader 5 refused the terminal/login. Check ENTAGON_MT5_LOGIN, "
                "ENTAGON_MT5_PASSWORD and ENTAGON_MT5_SERVER.",
                502,
            )
        self._initialised = True

    def symbol_spec(self, symbol: str) -> dict[str, Any]:
        self._ensure()
        info = self.client.call("symbol_info", symbol=symbol)
        if not info:
            raise AppError("mt5_symbol_missing", f"MT5 has no symbol {symbol}.", 422)
        if isinstance(info, dict):
            return info
        return {
            "digits": getattr(info, "digits", 5),
            "point": getattr(info, "point", 0.00001),
            "volume_min": getattr(info, "volume_min", 0.01),
            "volume_max": getattr(info, "volume_max", 100.0),
            "volume_step": getattr(info, "volume_step", 0.01),
            "trade_contract_size": getattr(info, "trade_contract_size", 100000.0),
            "trade_stops_level": getattr(info, "trade_stops_level", 0),
            "trade_freeze_level": getattr(info, "trade_freeze_level", 0),
        }

    def normalize_volume(self, spec: dict[str, Any], quantity: float) -> float:
        step = float(spec.get("volume_step") or 0.01)
        minimum = float(spec.get("volume_min") or step)
        maximum = float(spec.get("volume_max") or 100.0)
        volume = _round_step(min(quantity, maximum), step)
        if volume < minimum:
            raise AppError(
                "order_size_invalid",
                f"Volume {quantity:.4f} is below the broker minimum {minimum:.4f} for this symbol.",
                422,
            )
        return round(volume, 8)

    def modify(self, ticket: int | str, symbol: str, sl: float, tp: float | None = None) -> dict[str, Any]:
        """Move the stop/target on an open MT5 deal by ticket (break-even / trailing)."""
        self._ensure()
        params: dict[str, Any] = {"ticket": int(ticket), "symbol": symbol, "sl": float(sl)}
        if tp is not None:
            params["tp"] = float(tp)
        result = self.client.call("order_modify", **params)
        if result is False or (isinstance(result, dict) and result.get("retcode") not in (None, 0, 10009)):
            raise AppError(
                "modify_rejected",
                f"MetaTrader 5 rejected the stop update for ticket {ticket}.",
                502,
                {"result": result},
            )
        return {"status": "modified", "environment": self.environment, "ticket": int(ticket), "result": result}

    def build_request(self, order: MT5Order, spec: dict[str, Any]) -> dict[str, Any]:
        self._ensure()
        tick = self.client.call("symbol_info_tick", symbol=order.symbol)
        if isinstance(tick, dict):
            bid, ask = float(tick["bid"]), float(tick["ask"])
        else:
            bid, ask = float(tick.bid), float(tick.ask)
        price = ask if order.side == "buy" else bid
        point = float(spec.get("point") or 0.00001)
        stops_level = float(spec.get("trade_stops_level") or 0)
        min_distance = stops_level * point
        if abs(price - order.sl_price) < min_distance:
            raise AppError(
                "stop_too_close",
                f"Stop is {abs(price - order.sl_price):.6g} away; broker requires "
                f"{min_distance:.6g}. The risk gate should have widened it.",
                422,
            )
        if abs(order.tp_price - price) < min_distance:
            raise AppError(
                "target_too_close",
                f"Target is {abs(order.tp_price - price):.6g} away; broker requires {min_distance:.6g}.",
                422,
            )
        volume = self.normalize_volume(spec, float(order.quantity))
        digits = int(spec.get("digits") or 5)
        return {
            "action": TRADE_ACTION_DEAL,
            "symbol": order.symbol,
            "volume": volume,
            "type": ORDER_TYPE_BUY if order.side == "buy" else ORDER_TYPE_SELL,
            "price": round(price, digits),
            "sl": round(order.sl_price, digits),
            "tp": round(order.tp_price, digits),
            "deviation": order.deviation,
            "magic": MAGIC,
            "comment": order.comment[:26],
            "type_time": ORDER_TIME_GTC,
            "type_filling": ORDER_FILLING_IOC,
        }

    def place(self, order: MT5Order) -> dict[str, Any]:
        missing = risk_manager.stop_loss_present(order.sl_price)
        if missing:
            raise AppError("stop_loss_required", missing, 422)
        spec = self.symbol_spec(order.symbol)
        request = self.build_request(order, spec)
        result = self.client.call("order_send", request=request)
        if isinstance(result, dict):
            retcode = int(result.get("retcode", 0))
            payload = result
        else:
            retcode = int(getattr(result, "retcode", 0))
            payload = {
                "retcode": retcode,
                "order": getattr(result, "order", 0),
                "deal": getattr(result, "deal", 0),
                "volume": getattr(result, "volume", 0),
                "price": getattr(result, "price", 0),
                "comment": getattr(result, "comment", ""),
            }
        if retcode not in (TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED):
            last_error = self.client.call("last_error")
            raise AppError(
                "order_rejected",
                f"MT5 rejected the order (retcode {retcode}): {payload.get('comment') or last_error}",
                502,
                {"request": request, "result": payload},
            )
        return {
            "status": "filled",
            "environment": self.environment,
            "broker": "mt5",
            "order_id": str(payload.get("order", "")),
            "deal_id": str(payload.get("deal", "")),
            "price": float(payload.get("price") or request["price"]),
            "volume": float(payload.get("volume") or request["volume"]),
            "request": request,
            "result": payload,
        }
