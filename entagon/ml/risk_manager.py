"""Hardcoded safety measures for the AI trading bot.

FROZEN SECTION. Everything in this module is a fixed rule, not a preference: the values
below are never read from the database, the environment, the settings screen or the LLM,
and nothing in the API can widen them. The only way to change them is to edit this file,
which leaves a reviewable diff — that is the point.

The three rules:

1. Max risk per trade: at most 1% of total capital may sit between entry and stop.
2. Daily drawdown limit: a 3% realized loss in one UTC day pauses trading until the next
   UTC midnight.
3. Mandatory stop loss: a decision without a valid stop loss is never opened.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Any, Iterable

GUARDRAIL_VERSION = "safety-1"


@dataclass(frozen=True)
class Guardrails:
    """Immutable limits. Do not make these fields configurable, per-platform or per-user."""

    max_risk_per_trade_pct: float = 1.0
    daily_drawdown_limit_pct: float = 3.0
    require_stop_loss: bool = True


GUARDRAILS = Guardrails()


# ---------------------------------------------------------------- rule 1: risk per trade
def clamp_risk_pct(requested: float | None) -> float:
    """Return the risk actually allowed for one trade: never above the 1% ceiling.

    A value that is missing, non-finite or not positive is treated as zero risk, so a bad
    setting can only ever shrink the position, never grow it.
    """
    try:
        value = float(requested)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(value) or value <= 0:
        return 0.0
    return min(value, GUARDRAILS.max_risk_per_trade_pct)


# ---------------------------------------------------------------- rule 2: daily drawdown
def loss_pct_of_equity(equity: float, realized_today: float) -> float:
    """Percentage of equity lost today (0 when flat or in profit)."""
    if equity <= 0 or realized_today >= 0:
        return 0.0
    return (-realized_today / equity) * 100.0


def drawdown_breached(equity: float, realized_today: float) -> bool:
    """True once today's realized loss reaches the hard daily limit."""
    return loss_pct_of_equity(equity, realized_today) >= GUARDRAILS.daily_drawdown_limit_pct


def next_utc_midnight(now: datetime | None = None) -> datetime:
    """The moment the bot is allowed to trade again after a daily-drawdown pause."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return datetime.combine(current.date() + timedelta(days=1), time(0, 0), tzinfo=timezone.utc)


def drawdown_reason(equity: float, realized_today: float) -> str:
    return (
        f"Daily drawdown limit hit: realized {realized_today:.2f} on {equity:.2f} equity is "
        f"{loss_pct_of_equity(equity, realized_today):.2f}% of the account, at or beyond the "
        f"{GUARDRAILS.daily_drawdown_limit_pct:.1f}% hard limit. Trading sleeps until the "
        "next UTC midnight."
    )


# ---------------------------------------------------------------- rule 3: stop loss
def stop_loss_problems(
    action: str,
    sl_price: Any,
    tp_price: Any,
    price: float,
) -> list[str]:
    """Blocking problems with a decision's protection levels; empty means a valid stop exists.

    Rejecting here is unconditional: an order without a usable stop loss must never reach an
    executor, whatever the prompt, model or caller says.
    """
    try:
        stop = float(sl_price)
    except (TypeError, ValueError):
        return ["Mandatory stop loss is missing: sl_price must be a number."]
    if not math.isfinite(stop):
        return ["Mandatory stop loss is missing: sl_price must be a finite number."]
    if stop <= 0:
        return ["Mandatory stop loss is missing: sl_price must be greater than 0."]
    if stop == price:
        return ["Mandatory stop loss is invalid: sl_price equals the entry price."]
    if action == "BUY" and stop > price:
        return ["BUY needs sl_price < price."]
    if action == "SELL" and stop < price:
        return ["SELL needs sl_price > price."]
    return []


def stop_loss_present(sl_price: Any) -> str | None:
    """Executor-level check: a stop value that is a usable positive number, or an error."""
    try:
        stop = float(sl_price)
    except (TypeError, ValueError):
        return "Mandatory stop loss is missing: sl_price must be a number."
    if not math.isfinite(stop) or stop <= 0:
        return "Mandatory stop loss is missing: sl_price must be a finite number above 0."
    return None


# ---------------------------------------------------------------- introspection
def describe() -> dict[str, Any]:
    """The numbers as the API and CLI show them, so the operator can audit them."""
    return {
        "version": GUARDRAIL_VERSION,
        "max_risk_per_trade_pct": GUARDRAILS.max_risk_per_trade_pct,
        "daily_drawdown_limit_pct": GUARDRAILS.daily_drawdown_limit_pct,
        "require_stop_loss": GUARDRAILS.require_stop_loss,
        "source": "entagon/ml/risk_manager.py",
        "editable_at_runtime": False,
    }


def assert_intact(version: str | None = None) -> None:
    """Fail loudly if the frozen block was weakened at import time (tamper check)."""
    problems: list[str] = []
    if GUARDRAILS.max_risk_per_trade_pct > 1.0:
        problems.append("risk per trade above 1%")
    if GUARDRAILS.daily_drawdown_limit_pct > 3.0:
        problems.append("daily drawdown limit above 3%")
    if not GUARDRAILS.require_stop_loss:
        problems.append("stop loss requirement disabled")
    if version is not None and version != GUARDRAIL_VERSION:
        problems.append(f"guardrail version {version!r} != {GUARDRAIL_VERSION!r}")
    if problems:
        raise RuntimeError("Safety guardrails were modified: " + "; ".join(problems))


def iter_rules() -> Iterable[tuple[str, str]]:
    """Human-readable rule list for CLI output."""
    yield ("Max risk per trade", f"{GUARDRAILS.max_risk_per_trade_pct:.1f}% of capital")
    yield ("Daily drawdown limit", f"{GUARDRAILS.daily_drawdown_limit_pct:.1f}% of equity, then pause until next UTC day")
    yield ("Mandatory stop loss", "on" if GUARDRAILS.require_stop_loss else "OFF")
