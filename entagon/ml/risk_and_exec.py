"""Static risk belt + exchange executor in one module, one shape for crypto and forex.

File 6 of the EA spec. Every order - Binance/Bybit spot or swap, Exness/OANDA MetaTrader 5,
paper - goes through the same two steps:

1. ``plan``  - the frozen guardrails from ``risk_manager`` decide, the stop loss fixes the
   size so the worst case is at most 1% of capital, and a size that rounds to zero under the
   broker's volume step is refused instead of rounded up.
2. ``execute`` - the plan is sent to ccxt (crypto) or MetaTrader 5 (forex) with the stop and
   target attached exchange-side, so a filled position stays protected if this process dies.

Paper calls never touch a broker: they return the simulated fill.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from entagon.errors import AppError
from entagon.ml import risk, risk_manager
from entagon.ml.executor_crypto import CryptoExecutor, CryptoOrder, decision_side, paper_fill
from entagon.ml.executor_mt5 import MT5Executor, MT5Order
from entagon.ml.llm_brain import Decision

CRYPTO = "crypto"
FOREX = "forex"


def market_kind(platform_kind: str | None) -> str:
    """Crypto platforms trade through ccxt; every other platform is a broker (MT5)."""
    return CRYPTO if platform_kind == CRYPTO else FOREX


@dataclass(frozen=True)
class RiskPlan:
    """An order that survived the guardrails: a valid stop, a size derived from that stop."""

    kind: str
    symbol: str
    side: str
    quantity: Decimal
    entry_price: float
    sl_price: float
    tp_price: float
    risk_pct: float
    contract_size: float = 1.0
    spec: dict[str, Any] = field(default_factory=dict)


def forex_spec(symbol: str, *, environment: str = "paper", client: Any = None) -> dict[str, Any]:
    """Volume step, min/max volume and contract size for an MT5 symbol."""
    return MT5Executor(client=client, environment=environment).symbol_spec(symbol)


def plan(
    *,
    kind: str,
    symbol: str,
    decision: Decision,
    price: float,
    equity: float,
    risk_pct: float,
    spec: dict[str, Any] | None = None,
) -> RiskPlan:
    """Guardrails -> side -> size. Raises ``AppError`` when the order may not be sent."""
    guard = risk_manager.stop_loss_problems(
        decision.action, decision.sl_price, decision.tp_price, price
    )
    if guard:
        raise AppError("stop_loss_required", " ".join(guard), 422)
    if equity <= 0:
        raise AppError(
            "no_balance",
            f"No balance is recorded for {symbol}, so there is nothing to size a position "
            "against. Record a starting balance for this platform and environment first.",
            409,
        )
    side = decision_side(decision)
    broker: dict[str, Any] = {}
    if kind == FOREX and spec:
        broker = {
            "qty_step": float(spec.get("volume_step") or 0.01),
            "min_qty": float(spec.get("volume_min") or 0.01),
            "max_qty": float(spec.get("volume_max") or 100.0),
            "contract_size": float(spec.get("trade_contract_size") or 1.0),
        }
    quantity = risk.position_size(equity, risk_pct, price, decision.sl_price, **broker)
    quantity = risk.require_quantity(quantity, symbol)
    return RiskPlan(
        kind=kind,
        symbol=symbol,
        side=side,
        quantity=quantity,
        entry_price=price,
        sl_price=decision.sl_price,
        tp_price=decision.tp_price,
        risk_pct=risk_pct,
        contract_size=broker.get("contract_size", 1.0),
        spec=dict(spec or {}),
    )


def modify_position(
    *,
    kind: str,
    symbol: str,
    side: str,
    ticket: str | None,
    stop_price: float,
    limit_price: float | None = None,
    take_profit: float | None = None,
    quantity: float = 0.0,
    environment: str = "paper",
    platform_id: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    crypto_market: str = "spot",
    mt5_client: Any = None,
) -> dict[str, Any]:
    """Move broker-side protection to `stop_price`; paper positions have no broker order."""
    if environment == "paper":
        return {"status": "paper", "stop_price": stop_price}
    if kind == CRYPTO:
        if not platform_id:
            raise AppError("platform_required", "A crypto stop update needs the exchange id.", 422)
        executor = CryptoExecutor(
            exchange_id=platform_id,
            api_key=api_key,
            api_secret=api_secret,
            environment=environment,
            market=crypto_market,
        )
        return executor.modify(
            symbol=symbol,
            stop_order_id=ticket,
            side="sell" if side == "buy" else "buy",
            amount=quantity,
            stop_price=stop_price,
            limit_price=limit_price,
        )
    executor = MT5Executor(client=mt5_client, environment=environment)
    if not ticket:
        raise AppError("modify_required_id", "The MT5 position has no ticket to modify.", 409)
    return executor.modify(ticket, symbol, stop_price, take_profit)


def execute(
    order: RiskPlan,
    *,
    environment: str = "paper",
    platform_id: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    crypto_market: str = "spot",
    mt5_client: Any = None,
) -> dict[str, Any]:
    """Send the plan: simulated on paper, ccxt for crypto, MetaTrader 5 for forex."""
    if environment == "paper":
        return paper_fill(
            order.symbol, order.side, order.quantity, order.entry_price, order.sl_price, order.tp_price
        )
    if order.kind == CRYPTO:
        if not platform_id:
            raise AppError("platform_required", "A crypto order needs the exchange id.", 422)
        executor = CryptoExecutor(
            exchange_id=platform_id,
            api_key=api_key,
            api_secret=api_secret,
            environment=environment,
            market=crypto_market,
        )
        return executor.place(
            CryptoOrder(
                exchange_id=platform_id,
                symbol=order.symbol,
                side=order.side,
                quantity=order.quantity,
                entry_price=order.entry_price,
                sl_price=order.sl_price,
                tp_price=order.tp_price,
            )
        )
    executor = MT5Executor(client=mt5_client, environment=environment)
    return executor.place(
        MT5Order(
            symbol=order.symbol,
            side=order.side,
            quantity=order.quantity,
            entry_price=order.entry_price,
            sl_price=order.sl_price,
            tp_price=order.tp_price,
        )
    )
