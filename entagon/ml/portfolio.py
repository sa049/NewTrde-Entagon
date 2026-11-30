"""Portfolio-level risk on top of the per-trade belt.

Three questions the single-trade gate cannot answer:

* **Concentration** - three long crypto positions are "3 of 3" for `max_open_positions`, but
  they are one bet on the same factor. Correlation is measured on the recent return series of
  each symbol, so the check needs no symbol table and no assumptions about asset classes.
* **Exposure** - the absolute notional of everything pointing the same way, versus equity.
* **Curve throttle** - the account's own equity against its moving average: while it is below
  it, risk per trade is halved instead of doubled down.

Everything here is pure: the caller passes numbers and return series, no DB or network.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import numpy as np

# Below this the correlation of two short return series is noise.
MIN_CORRELATION_BARS = 30
# Equity curve: number of trades/snapshots used for the moving average.
CURVE_WINDOW = 20


def returns(series: Sequence[float]) -> np.ndarray:
    values = np.asarray([float(v) for v in series], dtype="float64")
    if len(values) < 2:
        return np.array([], dtype="float64")
    out = np.diff(values) / values[:-1]
    return out[np.isfinite(out)]


def correlation(series_a: Sequence[float], series_b: Sequence[float]) -> float | None:
    """Pearson correlation of two close-price series over their overlap, or None if too short."""
    a = returns(series_a)
    b = returns(series_b)
    size = min(len(a), len(b))
    if size < MIN_CORRELATION_BARS:
        return None
    a, b = a[-size:], b[-size:]
    if a.std() == 0 or b.std() == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def correlation_problems(
    candidate: str,
    side: str,
    open_positions: Iterable[dict],
    candidate_series: Sequence[float] | None,
    series_by_symbol: dict[str, Sequence[float]],
    max_correlation: float,
) -> list[str]:
    """Reject a position that duplicates an open same-side bet on a correlated instrument."""
    if candidate_series is None or max_correlation <= 0:
        return []
    problems: list[str] = []
    for position in open_positions:
        if str(position.get("side")) != side:
            continue
        other = str(position.get("symbol"))
        if other == candidate:
            continue
        other_series = series_by_symbol.get(other)
        if not other_series:
            continue
        corr = correlation(candidate_series, other_series)
        if corr is not None and corr >= max_correlation:
            problems.append(
                f"correlated_exposure: {candidate} is {corr:.2f} correlated with the open "
                f"{side} position in {other}; same-direction entries are capped at "
                f"{max_correlation:.2f}."
            )
    return problems


def exposure_problems(
    side: str,
    notional: float,
    equity: float,
    open_positions: Iterable[dict],
    max_exposure_multiple: float,
) -> list[str]:
    """Cap same-direction notional (existing size + this order) at a multiple of equity."""
    if max_exposure_multiple <= 0 or equity <= 0:
        return []
    same_side = sum(
        float(p.get("notional") or 0)
        for p in open_positions
        if str(p.get("side")) == side
    )
    limit = equity * max_exposure_multiple
    if same_side + notional > limit:
        return [
            f"exposure_cap: {side} notional would reach {same_side + notional:.2f} against "
            f"equity {equity:.2f} (limit {limit:.2f}, {max_exposure_multiple:.1f}x)."
        ]
    return []


def throttle_factor(
    equity_curve: Sequence[float], drawdown_pct: float, now_equity: float | None = None
) -> tuple[float, str | None]:
    """Risk multiplier and the reason: 0.5 when equity is this far under its moving average."""
    if drawdown_pct <= 0:
        return 1.0, None
    values = [float(v) for v in equity_curve if v is not None]
    if now_equity is not None:
        values.append(float(now_equity))
    if len(values) < 2:
        return 1.0, None
    window = values[-CURVE_WINDOW:]
    average = sum(window) / len(window)
    if average <= 0:
        return 1.0, None
    current = window[-1]
    gap = (average - current) / average * 100
    if gap >= drawdown_pct:
        return 0.5, (
            f"equity_throttle: equity {current:.2f} is {gap:.1f}% under its "
            f"{len(window)}-point average {average:.2f}; risk per trade halved."
        )
    return 1.0, None


def spread_problem(spread_pct: float | None, limit_pct: float, symbol: str) -> list[str]:
    """Reject an entry when the venue's spread eats a large share of the intended move."""
    if spread_pct is None or limit_pct <= 0:
        return []
    if spread_pct > limit_pct:
        return [
            f"spread_too_wide: {symbol} bid/ask spread is {spread_pct:.3f}% of price, above "
            f"the {limit_pct:.3f}% limit; wait for the book to tighten."
        ]
    return []
