"""Technical indicators and the feature frame shared by training and inference.

pandas_ta is used when it is importable (Termux/Python <= 3.13 with numba); every
indicator falls back to an equivalent pandas implementation, so the feature set is
identical everywhere. Both paths must produce the same columns - `tests/test_ml.py`
checks the fallback against hand-computed values and, when pandas_ta is present,
checks that both paths agree.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

try:  # pragma: no cover - depends on the interpreter the bot runs on
    import pandas_ta as ta

    PANDAS_TA_AVAILABLE = True
except Exception:  # noqa: BLE001 - import errors (numba/numpy pin) mean fallback math
    ta = None
    PANDAS_TA_AVAILABLE = False

FEATURE_VERSION = "v1"

FEATURE_COLUMNS = [
    "ret_1",
    "ret_3",
    "ret_6",
    "ret_12",
    "ret_24",
    "ema_20_gap",
    "ema_50_gap",
    "ema_200_gap",
    "ema_20_50_spread",
    "rsi_14",
    "macd_hist_pct",
    "macd_line_pct",
    "atr_pct",
    "bb_width",
    "bb_percent_b",
    "adx_14",
    "dmi_plus",
    "dmi_minus",
    "stoch_k",
    "stoch_d",
    "obv_slope",
    "volume_z",
    "body_ratio",
    "upper_wick_ratio",
    "lower_wick_ratio",
    "range_pct",
    "vol_24",
    "hour_sin",
    "hour_cos",
    "dow_sin",
    "dow_cos",
]

OHLCV_COLUMNS = ("open", "high", "low", "close", "volume")

# Bars per step up from the bot's timeframe, used for the higher-timeframe context.
HIGHER_TIMEFRAMES = {"1h": (("4h", 4), ("1d", 24)), "4h": (("1d", 6),), "1d": (("1w", 7),)}


def resample_ohlcv(frame: pd.DataFrame, factor: int) -> pd.DataFrame:
    """Fold `factor` consecutive bars into one (4 x 1h -> 4h) without looking ahead.

    Bars are grouped by position, so a partially formed group still yields a bar built only
    from candles that have already closed.
    """
    if factor < 2:
        raise ValueError("factor must be at least 2")
    if len(frame) < factor:
        return frame.iloc[0:0].copy()
    groups = np.arange(len(frame)) // factor
    grouped = frame.groupby(groups, sort=True)
    out = pd.DataFrame(
        {
            "open": grouped["open"].first(),
            "high": grouped["high"].max(),
            "low": grouped["low"].min(),
            "close": grouped["close"].last(),
            "volume": grouped["volume"].sum(),
        }
    )
    out.index = frame.index[::factor][: len(out)]
    return out


def higher_timeframe_summary(candles: pd.DataFrame, label: str, factor: int) -> dict[str, object]:
    """Trend, momentum and volatility of an aggregated frame, for the LLM's context block."""
    frame = resample_ohlcv(candles, factor)
    if len(frame) < 60:
        return {"timeframe": label, "bars": int(len(frame)), "available": False}
    close, high, low = frame["close"], frame["high"], frame["low"]
    ema_50 = _ema(close, 50)
    atr = _atr(high, low, close, 14)
    rsi = _rsi(close, 14)
    price = float(close.iloc[-1])
    window = close.tail(20)
    span = float(window.max() - window.min())
    position = (price - float(window.min())) / span if span > 0 else 0.5
    gap = price / float(ema_50.iloc[-1]) - 1 if float(ema_50.iloc[-1]) else 0.0
    trend = "up" if gap > 0.003 else ("down" if gap < -0.003 else "sideways")
    return {
        "timeframe": label,
        "available": True,
        "bars": int(len(frame)),
        "price": round(price, 8),
        "trend": trend,
        "ema_50_gap_pct": round(gap * 100, 3),
        "rsi_14": round(float(rsi.iloc[-1]), 2),
        "atr_pct": round(float(atr.iloc[-1]) / price * 100, 3),
        "position_in_20bar_range": round(position, 3),
        "range_high_20": round(float(window.max()), 8),
        "range_low_20": round(float(window.min()), 8),
    }


def higher_timeframes(candles: pd.DataFrame, timeframe: str) -> list[dict[str, object]]:
    """One summary per higher timeframe defined for `timeframe` (empty when none apply)."""
    return [
        higher_timeframe_summary(candles, label, factor)
        for label, factor in HIGHER_TIMEFRAMES.get(timeframe, ())
    ]


def _ema(close: pd.Series, length: int) -> pd.Series:
    if ta is not None:
        try:
            return ta.ema(close, length=length)
        except Exception:  # noqa: BLE001 - any pandas_ta API mismatch uses fallback
            pass
    return close.ewm(span=length, adjust=False, min_periods=length).mean()


def _rsi(close: pd.Series, length: int = 14) -> pd.Series:
    if ta is not None:
        try:
            return ta.rsi(close, length=length)
        except Exception:  # noqa: BLE001
            pass
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    avg_loss = loss.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    rs = avg_gain / avg_loss.replace(0.0, float("nan"))
    rsi = 100 - (100 / (1 + rs))
    return rsi.where(avg_loss != 0, 100.0)


def _atr(high: pd.Series, low: pd.Series, close: pd.Series, length: int = 14) -> pd.Series:
    if ta is not None:
        try:
            return ta.atr(high, low, close, length=length)
        except Exception:  # noqa: BLE001
            pass
    prev_close = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    return true_range.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()


def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    return pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)


def _adx(high: pd.Series, low: pd.Series, close: pd.Series, length: int = 14):
    up = high.diff()
    down = -low.diff()
    plus_dm = ((up > down) & (up > 0)).astype(float) * up.fillna(0.0)
    minus_dm = ((down > up) & (down > 0)).astype(float) * down.fillna(0.0)
    atr = _true_range(high, low, close).ewm(alpha=1 / length, adjust=False).mean()
    plus_di = 100 * plus_dm.ewm(alpha=1 / length, adjust=False).mean() / atr
    minus_di = 100 * minus_dm.ewm(alpha=1 / length, adjust=False).mean() / atr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, float("nan"))
    adx = dx.ewm(alpha=1 / length, adjust=False).mean()
    return adx, plus_di, minus_di


def _obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    direction = close.diff().apply(lambda value: 1 if value > 0 else (-1 if value < 0 else 0))
    return (direction * volume).fillna(0.0).cumsum()


def _slope(series: pd.Series, window: int) -> pd.Series:
    """Normalised least-squares slope over `window` bars."""
    x = pd.Series(range(window), dtype=float)
    x_centered = x - x.mean()
    denom = float((x_centered**2).sum())
    rolled = series.rolling(window=window, min_periods=window).apply(
        lambda values: float((x_centered * (values - values.mean())).sum() / denom),
        raw=True,
    )
    return rolled


def build_feature_frame(candles: pd.DataFrame) -> pd.DataFrame:
    """Add indicator features to an OHLCV frame; rows with incomplete windows are dropped."""
    missing = [name for name in OHLCV_COLUMNS if name not in candles.columns]
    if missing:
        raise ValueError(f"candles missing columns: {', '.join(missing)}")
    df = candles.copy()
    close, high, low, volume = df["close"], df["high"], df["low"], df["volume"]

    out = pd.DataFrame(index=df.index)
    for span in (1, 3, 6, 12, 24):
        out[f"ret_{span}"] = close.pct_change(span, fill_method=None)

    ema_20, ema_50, ema_200 = _ema(close, 20), _ema(close, 50), _ema(close, 200)
    out["ema_20_gap"] = close / ema_20 - 1
    out["ema_50_gap"] = close / ema_50 - 1
    out["ema_200_gap"] = close / ema_200 - 1
    out["ema_20_50_spread"] = ema_20 / ema_50 - 1

    out["rsi_14"] = _rsi(close, 14)

    ema_12, ema_26 = _ema(close, 12), _ema(close, 26)
    macd_line = ema_12 - ema_26
    macd_signal = macd_line.ewm(span=9, adjust=False, min_periods=9).mean()
    out["macd_line_pct"] = macd_line / close
    out["macd_hist_pct"] = (macd_line - macd_signal) / close

    atr = _atr(high, low, close, 14)
    out["atr_pct"] = atr / close

    sma_20 = close.rolling(20, min_periods=20).mean()
    std_20 = close.rolling(20, min_periods=20).std(ddof=0)
    upper, lower = sma_20 + 2 * std_20, sma_20 - 2 * std_20
    out["bb_width"] = (upper - lower) / sma_20
    out["bb_percent_b"] = (close - lower) / (upper - lower).replace(0.0, float("nan"))

    adx, plus_di, minus_di = _adx(high, low, close, 14)
    out["adx_14"] = adx
    out["dmi_plus"] = plus_di
    out["dmi_minus"] = minus_di

    lowest_low = low.rolling(14, min_periods=14).min()
    highest_high = high.rolling(14, min_periods=14).max()
    stoch_k = 100 * (close - lowest_low) / (highest_high - lowest_low).replace(0.0, float("nan"))
    out["stoch_k"] = stoch_k
    out["stoch_d"] = stoch_k.rolling(3, min_periods=3).mean()

    out["obv_slope"] = _slope(_obv(close, volume), 10) / volume.rolling(10).mean().replace(
        0.0, float("nan")
    )
    volume_mean = volume.rolling(24, min_periods=24).mean()
    volume_std = volume.rolling(24, min_periods=24).std(ddof=0)
    out["volume_z"] = (volume - volume_mean) / volume_std.replace(0.0, float("nan"))

    bar_range = (high - low).replace(0.0, float("nan"))
    out["body_ratio"] = (close - df["open"]) / bar_range
    out["upper_wick_ratio"] = (high - close.combine(df["open"], max)) / bar_range
    out["lower_wick_ratio"] = (close.combine(df["open"], min) - low) / bar_range
    out["range_pct"] = bar_range / close
    out["vol_24"] = close.pct_change(fill_method=None).rolling(24, min_periods=24).std(ddof=0)

    index = pd.DatetimeIndex(df.index)
    if index.tz is None:
        index = index.tz_localize("UTC")
    hour = index.hour + index.minute / 60.0
    out["hour_sin"] = [math.sin(2 * math.pi * value / 24) for value in hour]
    out["hour_cos"] = [math.cos(2 * math.pi * value / 24) for value in hour]
    dow = np.asarray(getattr(index, "day_of_week", None) if hasattr(index, "day_of_week") else index.dayofweek, dtype=float)
    out["dow_sin"] = np.sin(2 * math.pi * dow / 7)
    out["dow_cos"] = np.cos(2 * math.pi * dow / 7)

    out = out[FEATURE_COLUMNS]
    out["open"] = df["open"]
    out["high"] = df["high"]
    out["low"] = df["low"]
    out["close"] = df["close"]
    out["volume"] = df["volume"]
    return out


def support_resistance(
    candles: pd.DataFrame, lookback: int = 120, swing: int = 3, levels: int = 3
) -> dict[str, object]:
    """Nearest swing highs/lows around the last close, for the LLM's structure check.

    A swing low is a low lower than `swing` bars on each side; the nearest one below the
    price is support, the nearest swing high above it is resistance.
    """
    window = candles.tail(lookback)
    price = float(window["close"].iloc[-1])
    payload: dict[str, object] = {
        "price": round(price, 8),
        "lookback": int(len(window)),
        "swing": swing,
        "nearest_support": None,
        "nearest_resistance": None,
        "support": [],
        "resistance": [],
    }
    if len(window) < 2 * swing + 1:
        return payload

    highs = window["high"].to_numpy(dtype=float)
    lows = window["low"].to_numpy(dtype=float)
    resistance = sorted(
        {
            round(float(highs[i]), 8)
            for i in range(swing, len(highs) - swing)
            if highs[i] == highs[i - swing : i + swing + 1].max() and highs[i] > price
        }
    )
    support = sorted(
        {
            round(float(lows[i]), 8)
            for i in range(swing, len(lows) - swing)
            if lows[i] == lows[i - swing : i + swing + 1].min() and lows[i] < price
        },
        reverse=True,
    )
    payload["support"] = support[:levels]
    payload["resistance"] = resistance[:levels]
    payload["nearest_support"] = support[0] if support else None
    payload["nearest_resistance"] = resistance[0] if resistance else None
    return payload


def clean_feature_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Drop warm-up rows and rows where an infinite value slipped through."""
    columns = FEATURE_COLUMNS + ["close"]
    values = frame[columns].replace([float("inf"), float("-inf")], float("nan"))
    mask = values.notna().all(axis=1)
    cleaned = frame.loc[mask].copy()
    cleaned[FEATURE_COLUMNS] = cleaned[FEATURE_COLUMNS].astype("float64")
    return cleaned
