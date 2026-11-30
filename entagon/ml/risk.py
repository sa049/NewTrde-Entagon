"""Deterministic risk gate between the LLM and the broker.

The LLM proposes prices; this module decides whether the proposal is allowed at all and how
many units the stop implies. Nothing here trusts the model: every rule is re-checked in Python
so a hallucinated stop or an over-sized position never reaches an exchange.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from typing import Any

from entagon.errors import AppError
from entagon.ml import risk_manager
from entagon.ml.llm_brain import SYMBOL_ALIASES, Decision

DIRECTION = {"BUY": 1, "SELL": -1}
CRYPTO_BASES = ("BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOGE", "AVAX", "LINK", "TON")


@dataclass(frozen=True)
class RiskLimits:
    risk_per_trade_pct: float = 0.5
    min_risk_reward: float = 1.5
    max_open_positions: int = 3
    daily_loss_limit_pct: float = 3.0
    min_confidence: float | None = 0.60
    atr_multiple: float = 1.2

    @classmethod
    def from_settings(cls, settings: Any, min_confidence: float | None = None) -> "RiskLimits":
        """Settings may tighten the hardcoded guardrails, never loosen them."""
        return cls(
            risk_per_trade_pct=risk_manager.clamp_risk_pct(settings.risk_per_trade_pct),
            min_risk_reward=settings.min_risk_reward,
            max_open_positions=settings.max_open_positions,
            daily_loss_limit_pct=risk_manager.GUARDRAILS.daily_drawdown_limit_pct,
            min_confidence=settings.ml_min_confidence if min_confidence is None else min_confidence,
        )

    def as_prompt_values(self) -> dict[str, Any]:
        return {
            "risk_per_trade_pct": self.risk_per_trade_pct,
            "min_risk_reward": self.min_risk_reward,
            "min_confidence": self.min_confidence,
            "atr_multiple": self.atr_multiple,
        }


def canonical_symbol(symbol: str) -> str:
    cleaned = symbol.upper().replace("-", "/").replace("_", "/").strip()
    return SYMBOL_ALIASES.get(cleaned, cleaned)


def is_crypto(symbol: str) -> bool:
    return "/" in canonical_symbol(symbol)


def minimum_stop(price: float, symbol: str) -> float:
    canonical = canonical_symbol(symbol)
    if "/" in canonical:
        return price * 0.0015
    if canonical.startswith(("XAU", "XAG")):
        return price * 0.0008
    return 0.0002 if price < 50 else price * 0.0002


def position_size(
    equity: float,
    risk_pct: float,
    entry: float,
    stop: float,
    qty_step: float = 0.0,
    min_qty: float = 0.0,
    max_qty: float | None = None,
    contract_size: float = 1.0,
) -> Decimal:
    """Units such that (entry - stop) * units * contract_size == equity * risk_pct.

    Crypto: one unit is one coin (contract_size 1). MT5: one unit is one lot, and a lot is
    `trade_contract_size` base units (100 oz for XAUUSD, 100 000 EUR for EURUSD).
    """
    distance = abs(entry - stop) * max(contract_size, 1e-12)
    if equity <= 0 or distance <= 0:
        return Decimal("0")
    risk_pct = risk_manager.clamp_risk_pct(risk_pct)
    raw = (equity * risk_pct / 100.0) / distance
    if max_qty is not None:
        raw = min(raw, max_qty)
    step = qty_step or 0.0
    if step > 0:
        raw = float(Decimal(str(raw / step)).to_integral_value(rounding=ROUND_DOWN) * Decimal(str(step)))
    quantity = Decimal(str(round(raw, 10)))
    if min_qty and quantity < Decimal(str(min_qty)):
        return Decimal("0")
    return quantity


def validate_decision(
    decision: Decision,
    *,
    symbol: str,
    price: float,
    atr: float,
    probability_up: float,
    equity: float,
    open_positions: int,
    open_same_symbol: list[str],
    realized_today: float,
    limits: RiskLimits,
    confidence: float | None = None,
) -> list[str]:
    """Return the list of blocking problems; empty means the trade may proceed.

    ``confidence`` is the model's confidence in a tradable setup (a regime model answers for
    both sides); when omitted the confidence is read off ``probability_up`` as before.
    """
    problems: list[str] = []
    if decision.action == "WAIT":
        if decision.sl_price or decision.tp_price:
            problems.append("WAIT must carry sl_price = tp_price = 0.")
        return problems

    if canonical_symbol(decision.symbol) != canonical_symbol(symbol):
        problems.append(f"Decision is for {decision.symbol}, not {symbol}.")
        return problems

    # Hardcoded guardrail: no order without a valid stop loss, whatever the model said.
    guard = risk_manager.stop_loss_problems(
        decision.action, decision.sl_price, decision.tp_price, price
    )
    if guard:
        return problems + guard

    direction = DIRECTION[decision.action]
    probability = (
        confidence if confidence is not None else (probability_up if direction > 0 else 1 - probability_up)
    )
    if limits.min_confidence is not None and probability < limits.min_confidence:
        problems.append(
            f"ML confidence for {decision.action} is {probability:.2f}, below the "
            f"{limits.min_confidence:.2f} floor."
        )

    stop, target = decision.sl_price, decision.tp_price
    if direction > 0 and not (stop < price < target):
        problems.append("BUY needs sl_price < price < tp_price.")
    if direction < 0 and not (target < price < stop):
        problems.append("SELL needs tp_price < price < sl_price.")
    if problems:
        return problems

    stop_distance = abs(price - stop)
    reward = abs(target - price)
    if stop_distance < max(atr * 0.5, minimum_stop(price, symbol)):
        problems.append(
            f"Stop is {stop_distance:.6g} from price, inside market noise "
            f"(ATR {atr:.6g}, minimum {minimum_stop(price, symbol):.6g})."
        )
    ratio = reward / stop_distance if stop_distance else 0.0
    if ratio < limits.min_risk_reward:
        problems.append(
            f"Reward/risk {ratio:.2f} is below the {limits.min_risk_reward:.2f} minimum."
        )
    if open_positions >= limits.max_open_positions:
        problems.append(
            f"{open_positions} positions already open (limit {limits.max_open_positions})."
        )
    side = "long" if direction > 0 else "short"
    if side in open_same_symbol:
        problems.append(f"An open {side} position already exists on {symbol}.")
    if equity > 0 and risk_manager.drawdown_breached(equity, realized_today):
        problems.append(
            f"Daily loss {realized_today:.2f} hit the "
            f"{risk_manager.GUARDRAILS.daily_drawdown_limit_pct:.1f}% hard limit."
        )
    return problems


def require_quantity(quantity: Decimal, symbol: str) -> Decimal:
    if quantity <= 0:
        raise AppError(
            "position_too_small",
            f"Stop distance and risk budget give no tradable size for {symbol}. "
            "Widen the stop; risk per trade is capped at "
            f"{risk_manager.GUARDRAILS.max_risk_per_trade_pct:.1f}% of capital.",
            422,
        )
    return quantity
