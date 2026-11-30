"""Strategy registry: the trading rules a bot may run.

Every strategy is a pure function of closed candles — no state, no clock, no lookahead — so a
signal can be replayed and tested. `ai_discretionary` has no rule of its own: the worker hands
it to the hybrid brain (XGBoost + LLM risk manager). `manual` never trades by itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import pandas as pd

from entagon.errors import AppError

CRYPTO_SYMBOLS: tuple[str, ...] = ("BTC/USDT", "ETH/USDT")
FOREX_SYMBOLS: tuple[str, ...] = ("XAUUSD", "EURUSD")

Signal = tuple[str, str]  # ("BUY" | "SELL" | "WAIT", reason)


def _ema(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(span=length, adjust=False, min_periods=length).mean()


def _rsi(close: pd.Series, length: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    rs = gain / loss.replace(0, pd.NA)
    return (100 - 100 / (1 + rs)).astype(float)


def _atr(frame: pd.DataFrame, length: int = 14) -> pd.Series:
    high, low, close = frame["high"], frame["low"], frame["close"]
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()


def _momentum(frame: pd.DataFrame) -> Signal:
    close = frame["close"]
    fast, slow = _ema(close, 20), _ema(close, 50)
    rsi = _rsi(close)
    last_fast, last_slow, last_close = fast.iloc[-1], slow.iloc[-1], close.iloc[-1]
    last_rsi = rsi.iloc[-1]
    if pd.isna(last_fast) or pd.isna(last_slow) or pd.isna(last_rsi):
        return "WAIT", "Not enough candles for the momentum warm-up."
    if last_fast > last_slow and last_close > last_slow and last_rsi < 70:
        return "BUY", f"EMA20 {last_fast:.5g} above EMA50 {last_slow:.5g}, RSI {last_rsi:.1f}."
    if last_fast < last_slow and last_close < last_slow and last_rsi > 30:
        return "SELL", f"EMA20 {last_fast:.5g} below EMA50 {last_slow:.5g}, RSI {last_rsi:.1f}."
    return "WAIT", f"Trend and momentum disagree (RSI {last_rsi:.1f})."


def _mean_reversion(frame: pd.DataFrame) -> Signal:
    close = frame["close"]
    mean = close.rolling(20).mean()
    std = close.rolling(20).std(ddof=0)
    rsi = _rsi(close)
    if std.iloc[-1] in (0, None) or pd.isna(std.iloc[-1]) or pd.isna(rsi.iloc[-1]):
        return "WAIT", "Not enough candles for the mean-reversion warm-up."
    zscore = (close.iloc[-1] - mean.iloc[-1]) / std.iloc[-1]
    last_rsi = rsi.iloc[-1]
    if zscore <= -2 and last_rsi < 30:
        return "BUY", f"Close {zscore:.2f} sigma below the 20-bar mean, RSI {last_rsi:.1f}."
    if zscore >= 2 and last_rsi > 70:
        return "SELL", f"Close {zscore:.2f} sigma above the 20-bar mean, RSI {last_rsi:.1f}."
    return "WAIT", f"No stretch to fade (z {zscore:.2f}, RSI {last_rsi:.1f})."


def _breakout(frame: pd.DataFrame) -> Signal:
    if len(frame) < 21:
        return "WAIT", "Not enough candles for the breakout channel."
    close = frame["close"]
    upper = frame["high"].iloc[-21:-1].max()
    lower = frame["low"].iloc[-21:-1].min()
    last = close.iloc[-1]
    if last > upper:
        return "BUY", f"Close {last:.5g} broke the 20-bar high {upper:.5g}."
    if last < lower:
        return "SELL", f"Close {last:.5g} broke the 20-bar low {lower:.5g}."
    return "WAIT", f"Inside the 20-bar channel {lower:.5g}-{upper:.5g}."


def _delegated(frame: pd.DataFrame) -> Signal:
    return "WAIT", "Delegated to the AI EA (XGBoost probability + LLM risk manager)."


def _manual(frame: pd.DataFrame) -> Signal:
    return "WAIT", "Manual strategy: the worker never opens trades for it."


@dataclass(frozen=True)
class StrategySpec:
    name: str
    label: str
    description: str
    timeframe: str
    min_bars: int
    sl_atr: float
    tp_atr: float
    signal: Callable[[pd.DataFrame], Signal]
    symbols: dict[str, tuple[str, ...]]
    uses_llm: bool = False

    def symbols_for(self, kind: str) -> tuple[str, ...]:
        return self.symbols.get(kind, ())

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "label": self.label,
            "description": self.description,
            "timeframe": self.timeframe,
            "min_bars": self.min_bars,
            "sl_atr": self.sl_atr,
            "tp_atr": self.tp_atr,
            "uses_llm": self.uses_llm,
            "symbols": {kind: list(symbols) for kind, symbols in self.symbols.items()},
        }


REGISTRY: dict[str, StrategySpec] = {
    spec.name: spec
    for spec in (
        StrategySpec(
            name="momentum",
            label="Momentum",
            description="EMA20/EMA50 trend with an RSI filter; buys strength, sells weakness.",
            timeframe="1h",
            min_bars=120,
            sl_atr=1.5,
            tp_atr=3.0,
            signal=_momentum,
            symbols={"crypto": CRYPTO_SYMBOLS, "forex": FOREX_SYMBOLS},
        ),
        StrategySpec(
            name="mean_reversion",
            label="Mean reversion",
            description="Fades moves beyond 2 sigma of the 20-bar mean when RSI is stretched.",
            timeframe="15m",
            min_bars=80,
            sl_atr=2.0,
            tp_atr=2.5,
            signal=_mean_reversion,
            symbols={"crypto": CRYPTO_SYMBOLS, "forex": FOREX_SYMBOLS},
        ),
        StrategySpec(
            name="breakout",
            label="Breakout",
            description="Trades a close outside the previous 20-bar high/low channel.",
            timeframe="1h",
            min_bars=60,
            sl_atr=1.5,
            tp_atr=4.0,
            signal=_breakout,
            symbols={"crypto": CRYPTO_SYMBOLS, "forex": FOREX_SYMBOLS},
        ),
        StrategySpec(
            name="ai_discretionary",
            label="AI EA (hybrid brain)",
            description="XGBoost probability plus the LLM risk manager decide; no rule signal.",
            timeframe="1h",
            min_bars=300,
            sl_atr=1.5,
            tp_atr=3.0,
            signal=_delegated,
            symbols={"crypto": CRYPTO_SYMBOLS, "forex": FOREX_SYMBOLS},
            uses_llm=True,
        ),
        StrategySpec(
            name="manual",
            label="Manual",
            description="Trades are placed by hand; the worker only monitors and prices them.",
            timeframe="1h",
            min_bars=60,
            sl_atr=1.5,
            tp_atr=3.0,
            signal=_manual,
            symbols={"crypto": CRYPTO_SYMBOLS, "forex": FOREX_SYMBOLS},
        ),
    )
}


def names() -> list[str]:
    return list(REGISTRY)


def get(name: str) -> StrategySpec:
    spec = REGISTRY.get(name)
    if spec is None:
        raise AppError(
            "strategy_unknown",
            f"Unknown strategy '{name}'. Choose one of: {', '.join(REGISTRY)}.",
            422,
            {"strategies": list(REGISTRY)},
        )
    return spec


def evaluate(name: str, frame: pd.DataFrame) -> Signal:
    """Signal for closed candles, with warm-up handled by each strategy."""
    spec = get(name)
    if frame.empty:
        return "WAIT", "No candles to evaluate."
    return spec.signal(frame)


def atr_value(frame: pd.DataFrame) -> float:
    value = _atr(frame).iloc[-1]
    return float(value) if pd.notna(value) else 0.0


def protective_levels(spec: StrategySpec, action: str, price: float, atr: float) -> tuple[float, float]:
    """Stop and target from ATR; the risk gate still has the last word on them."""
    if atr <= 0:
        return 0.0, 0.0
    if action == "BUY":
        return round(price - spec.sl_atr * atr, 8), round(price + spec.tp_atr * atr, 8)
    return round(price + spec.sl_atr * atr, 8), round(price - spec.tp_atr * atr, 8)
