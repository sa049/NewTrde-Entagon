"""Order execution against a ccxt crypto exchange (spot or derivatives).

Live and testnet credentials are separate rows in the credentials table; testnet flips the
exchange into sandbox mode. Paper orders never touch the exchange and are filled at the last
candle close. Every call returns a plain dict that the caller stores in `order_records`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from entagon.errors import AppError
from entagon.ml import risk_manager
from entagon.ml.llm_brain import Decision

# ccxt exchanges whose testnet is reachable through set_sandbox_mode
SANDBOX_EXCHANGES = {"binance", "bybit", "kraken", "okx"}


@dataclass
class CryptoOrder:
    exchange_id: str
    symbol: str
    side: str  # "buy" | "sell"
    quantity: Decimal
    entry_price: float
    sl_price: float
    tp_price: float
    reduce_only: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


class CryptoExecutor:
    """Thin, auditable wrapper over ccxt: one market entry plus protective orders."""

    def __init__(
        self,
        exchange_id: str,
        api_key: str | None = None,
        api_secret: str | None = None,
        password: str | None = None,
        environment: str = "paper",
        market: str = "spot",
        sandbox: bool | None = None,
    ) -> None:
        self.exchange_id = exchange_id
        self.api_key = api_key
        self.api_secret = api_secret
        self.password = password
        self.environment = environment
        self.market = market
        self.sandbox = (environment == "testnet") if sandbox is None else sandbox

    def _exchange(self):
        if self.environment == "paper":
            raise AppError("paper_no_exchange", "Paper orders are simulated; no exchange client.", 400)
        try:
            import ccxt
        except ImportError as exc:  # pragma: no cover
            raise AppError("ccxt_missing", "The ccxt package is not installed.", 500) from exc
        if not hasattr(ccxt, self.exchange_id):
            raise AppError("exchange_unsupported", f"ccxt has no exchange '{self.exchange_id}'.", 422)
        options: dict[str, Any] = {
            "apiKey": self.api_key,
            "secret": self.api_secret,
            "enableRateLimit": True,
            "timeout": 30_000,
            "options": {"defaultType": self.market},
        }
        if self.password:
            options["password"] = self.password
        exchange = getattr(ccxt, self.exchange_id)(options)
        if self.sandbox:
            if self.exchange_id not in SANDBOX_EXCHANGES:
                raise AppError(
                    "sandbox_unsupported",
                    f"{self.exchange_id} has no ccxt sandbox mode; use paper or live.",
                    422,
                )
            exchange.set_sandbox_mode(True)
        return exchange

    @staticmethod
    def _fmt(exchange, symbol: str, quantity: Decimal, price: float | None = None) -> tuple[float, float | None]:
        amount = float(quantity)
        try:
            amount = float(exchange.amount_to_precision(symbol, amount))
        except Exception:  # noqa: BLE001 - precision helpers are exchange specific
            pass
        formatted_price = None
        if price is not None:
            try:
                formatted_price = float(exchange.price_to_precision(symbol, price))
            except Exception:  # noqa: BLE001
                formatted_price = price
        return amount, formatted_price

    def place(self, order: CryptoOrder, client=None) -> dict[str, Any]:
        missing = risk_manager.stop_loss_present(order.sl_price)
        if missing:
            raise AppError("stop_loss_required", missing, 422)
        exchange = client or self._exchange()
        if order.side == "sell" and self.market != "swap":
            raise AppError(
                "short_unsupported",
                "Spot markets cannot short; set ENTAGON_CRYPTO_MARKET=swap for SELL on a derivatives account.",
                422,
            )
        amount, _ = self._fmt(exchange, order.symbol, order.quantity)
        if amount <= 0:
            raise AppError("order_size_invalid", f"{order.quantity} rounds to zero on {order.symbol}.", 422)
        request = {
            "symbol": order.symbol,
            "side": order.side,
            "type": "market",
            "amount": amount,
            "params": {"reduceOnly": order.reduce_only} if self.market == "swap" else {},
        }
        try:
            entry = exchange.create_order(**request)
        except Exception as exc:  # noqa: BLE001 - ccxt error tree
            raise AppError(
                "order_rejected",
                f"{self.exchange_id} rejected the entry order: {exc}",
                502,
                {"request": request},
            ) from exc

        protection: dict[str, Any] = {"status": "none"}
        try:
            protection = self._protect(exchange, order, amount)
        except AppError as exc:
            protection = {"status": "failed", "error": exc.message, "details": exc.details}
        except Exception as exc:  # noqa: BLE001 - protection failure must not hide the fill
            protection = {"status": "failed", "error": str(exc)[:300]}
        return {
            "status": "filled",
            "environment": self.environment,
            "exchange": self.exchange_id,
            "entry": entry,
            "protection": protection,
            "request": {**request, "sl_price": order.sl_price, "tp_price": order.tp_price},
        }

    def modify(
        self,
        *,
        symbol: str,
        stop_order_id: str | None,
        side: str,
        amount: float,
        stop_price: float,
        limit_price: float | None = None,
        client=None,
    ) -> dict[str, Any]:
        """Move the stop on an existing conditional order (break-even / trailing).

        Only venues that expose ``editOrder`` are modified in place; on the others the caller
        is told plainly instead of stacking a second stop or cancelling protection blindly.
        """
        exchange = client or self._exchange()
        if not (exchange.has or {}).get("editOrder"):
            raise AppError(
                "modify_unsupported",
                f"{self.exchange_id} cannot edit a resting order; the stop stays where it is.",
                409,
                {"exchange": self.exchange_id},
            )
        if not stop_order_id:
            raise AppError(
                "modify_required_id",
                "The exchange did not return a stop order id, so it cannot be edited.",
                409,
            )
        price = limit_price if limit_price is not None else stop_price
        params = {"stopPrice": float(exchange.price_to_precision(symbol, stop_price))}
        try:
            edited = exchange.edit_order(
                stop_order_id, symbol, "stop_loss_limit", side, amount, price, params
            )
        except Exception as exc:  # noqa: BLE001 - ccxt error tree
            raise AppError(
                "modify_rejected", f"{self.exchange_id} rejected the stop update: {exc}", 502
            ) from exc
        return {"status": "modified", "exchange": self.exchange_id, "order": edited}

    def _protect(self, exchange, order: CryptoOrder, amount: float) -> dict[str, Any]:
        """Attach stop/target. Derivatives use native reduce-only protection orders."""
        close_side = "sell" if order.side == "buy" else "buy"
        stop, target = order.sl_price, order.tp_price
        if self.market == "swap":
            try:
                params = {
                    "reduceOnly": True,
                    "stopLoss": {"triggerPrice": float(exchange.price_to_precision(order.symbol, stop))},
                    "takeProfit": {"triggerPrice": float(exchange.price_to_precision(order.symbol, target))},
                }
                exchange.create_order(order.symbol, "market", close_side, amount, None, params)
                return {"status": "attached", "mode": "native"}
            except Exception as exc:  # noqa: BLE001
                raise AppError("protection_failed", f"Native protection rejected: {exc}", 502) from exc
        if order.side == "sell":
            raise AppError(
                "short_unsupported",
                "Spot markets cannot short; switch the crypto platform to swap/futures for SELL.",
                422,
            )
        stop_order = exchange.create_order(
            order.symbol,
            "stop_loss_limit",
            close_side,
            amount,
            float(exchange.price_to_precision(order.symbol, stop * 0.995)),
            {"stopPrice": float(exchange.price_to_precision(order.symbol, stop)), "timeInForce": "GTC"},
        )
        target_order = exchange.create_order(
            order.symbol,
            "take_profit_limit",
            close_side,
            amount,
            float(exchange.price_to_precision(order.symbol, target)),
            {"stopPrice": float(exchange.price_to_precision(order.symbol, target)), "timeInForce": "GTC"},
        )
        return {"status": "attached", "mode": "spot_conditional", "stop": stop_order, "target": target_order}


def paper_fill(symbol: str, side: str, quantity: Decimal, price: float, sl: float, tp: float) -> dict[str, Any]:
    """Simulated fill at the last close: identical bookkeeping for both executors."""
    return {
        "status": "filled",
        "environment": "paper",
        "simulated": True,
        "symbol": symbol,
        "side": side,
        "amount": float(quantity),
        "price": float(price),
        "sl_price": float(sl),
        "tp_price": float(tp),
        "fee": float(abs(quantity * Decimal(str(price))) * Decimal("0.0004")),
    }


def decision_side(decision: Decision) -> str:
    if decision.action == "BUY":
        return "buy"
    if decision.action == "SELL":
        return "sell"
    raise AppError("no_trade", "WAIT decisions carry no order.", 409)
