"""Market data: crypto candles through ccxt / Binance dumps, forex candles through MetaTrader 5.

Two families of source:

* ``ccxt`` for live/paginated exchange candles (Binance, Bybit, Kraken ...). Works from any
  machine that can reach the exchange REST API.
* ``data.binance.vision`` monthly dumps for multi-year backtests - the same OHLCV history
  without hundreds of paged API calls, and usable from regions where the REST API is
  geo-blocked (this sandbox gets HTTP 451 from api.binance.com).
* MetaTrader 5 for XAUUSD/EURUSD. The ``MetaTrader5`` package is Windows/Wine only, so on
  Linux/Termux the module is reached through an MT5 bridge (mt5linux or the tiny HTTP bridge
  documented in README): set ``ENTAGON_MT5_BRIDGE_URL``.
"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import httpx
import pandas as pd

from entagon.config import get_settings
from entagon.errors import AppError

TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h", "1d")
TIMEFRAME_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}

# MetaTrader 5 timeframe constants (part of the MT5 API surface).
MT5_TIMEFRAMES = {
    "1m": 1,
    "5m": 5,
    "15m": 15,
    "1h": 1_6385,
    "4h": 1_6388,
    "1d": 1_6408,
}

BINANCE_VISION_BASE = "https://data.binance.vision"
CRYPTO_EXCHANGES = {"binance": "binance", "bybit": "bybit", "kraken": "kraken"}
RETRYABLE_STATUSES = frozenset({401, 403, 408, 425, 429, 451})
# Broker symbols as they appear in an MT5 terminal.
MT5_SYMBOLS = {
    "XAUUSD": "XAUUSD",
    "EURUSD": "EURUSD",
    "GBPUSD": "GBPUSD",
    "USDJPY": "USDJPY",
    "XAGUSD": "XAGUSD",
}


def next_candle_close(timeframe: str, now: datetime | None = None) -> datetime:
    """UTC instant at which the candle currently forming on `timeframe` closes."""
    if timeframe not in TIMEFRAME_SECONDS:
        raise AppError("invalid_timeframe", f"timeframe must be one of {', '.join(TIMEFRAMES)}.", 422)
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    step = TIMEFRAME_SECONDS[timeframe]
    epoch = int(current.timestamp())
    return datetime.fromtimestamp(epoch - epoch % step + step, tz=timezone.utc)


def seconds_until_next_candle(timeframe: str, now: datetime | None = None) -> float:
    """Seconds until the forming candle closes; 0.0 when `now` sits exactly on a boundary."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    step = TIMEFRAME_SECONDS[timeframe] if timeframe in TIMEFRAME_SECONDS else None
    if step is None:
        raise AppError("invalid_timeframe", f"timeframe must be one of {', '.join(TIMEFRAMES)}.", 422)
    remaining = step - (current.timestamp() % step)
    return 0.0 if remaining >= step else remaining


def _cache_dir() -> Path:
    path = Path(get_settings().cache_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def normalize_candles(rows: Iterable[Iterable[Any]]) -> pd.DataFrame:
    """Build an indexed OHLCV frame from (ts, open, high, low, close, volume) rows."""
    frame = pd.DataFrame(list(rows), columns=["ts", "open", "high", "low", "close", "volume"])
    if frame.empty:
        return pd.DataFrame(
            columns=["open", "high", "low", "close", "volume"], index=pd.DatetimeIndex([])
        )
    frame["ts"] = pd.to_datetime(frame["ts"], unit="ms", utc=True)
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["open", "high", "low", "close"])
    frame = frame.drop_duplicates(subset="ts").set_index("ts").sort_index()
    return frame[["open", "high", "low", "close", "volume"]]


def _epoch_ms(value: int) -> int:
    """Binance dumps switched to microsecond timestamps in 2025; accept both."""
    if value > 10**17:  # nanoseconds
        return value // 1_000_000
    if value > 10**14:  # microseconds
        return value // 1_000
    return value


def fetch_ccxt_candles(
    exchange_id: str,
    symbol: str,
    timeframe: str,
    limit: int = 500,
    since: datetime | None = None,
    market: str = "spot",
) -> pd.DataFrame:
    """Paginated public OHLCV from an exchange through ccxt (spot unless `market` says otherwise)."""
    if timeframe not in TIMEFRAMES:
        raise AppError("invalid_timeframe", f"timeframe must be one of {', '.join(TIMEFRAMES)}.", 422)
    try:
        import ccxt
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise AppError("ccxt_missing", "The ccxt package is not installed.", 500) from exc
    if not hasattr(ccxt, exchange_id):
        raise AppError("exchange_unsupported", f"ccxt has no exchange '{exchange_id}'.", 422)

    exchange = getattr(ccxt, exchange_id)(
        {"enableRateLimit": True, "timeout": 20_000, "options": {"defaultType": market}}
    )
    step_ms = TIMEFRAME_SECONDS[timeframe] * 1000
    cursor = int(since.timestamp() * 1000) if since else exchange.milliseconds() - limit * step_ms
    collected: list[list[Any]] = []
    try:
        while len(collected) < limit:
            batch = exchange.fetch_ohlcv(symbol, timeframe, since=cursor, limit=min(1000, limit - len(collected)))
            if not batch:
                break
            collected.extend(batch)
            last = batch[-1][0]
            if last <= cursor:
                break
            cursor = last + step_ms
    except Exception as exc:  # noqa: BLE001 - ccxt raises many subclasses
        raise AppError(
            "market_data_unavailable",
            f"{exchange_id} did not return candles for {symbol}: {exc}",
            503,
            {"exchange": exchange_id, "symbol": symbol},
        ) from exc
    finally:
        close = getattr(exchange, "close", None)
        if callable(close):
            close()
    return normalize_candles(collected[-limit:])


def _binance_dump_url(symbol: str, interval: str, month: datetime, market: str) -> str:
    folder = "spot" if market == "spot" else "futures/um"
    pair = symbol.replace("/", "")
    return (
        f"{BINANCE_VISION_BASE}/data/{folder}/monthly/klines/{pair}/{interval}/"
        f"{pair}-{interval}-{month:%Y-%m}.zip"
    )


def _month_range(years: float, end: datetime | None = None) -> list[datetime]:
    end = end or datetime.now(timezone.utc)
    start = end - timedelta(days=int(round(years * 365.25)))
    months: list[datetime] = []
    cursor = datetime(start.year, start.month, 1, tzinfo=timezone.utc)
    last = datetime(end.year, end.month, 1, tzinfo=timezone.utc)
    while cursor <= last:
        months.append(cursor)
        cursor = datetime(cursor.year + (cursor.month // 12), cursor.month % 12 + 1, 1, tzinfo=timezone.utc)
    return months


def fetch_binance_dump_history(
    symbol: str,
    timeframe: str,
    years: float = 3.0,
    market: str = "spot",
    end: datetime | None = None,
    client: httpx.Client | None = None,
) -> pd.DataFrame:
    """Monthly kline dumps from data.binance.vision, cached on disk.

    Months without a published dump are counted in `frame.attrs["missing_months"]`; an auth,
    rate-limit, geo-block or server error aborts the load instead of silently shortening it.
    """
    if timeframe not in TIMEFRAMES:
        raise AppError("invalid_timeframe", f"timeframe must be one of {', '.join(TIMEFRAMES)}.", 422)
    frames: list[pd.DataFrame] = []
    missing_months = 0
    owns_client = client is None
    client = client or httpx.Client(timeout=60.0, follow_redirects=True)
    try:
        for month in _month_range(years, end):
            url = _binance_dump_url(symbol, timeframe, month, market)
            cached = _cache_dir() / f"{symbol.replace('/', '')}-{timeframe}-{month:%Y-%m}-{market}.zip"
            if cached.exists():
                payload = cached.read_bytes()
            else:
                response = client.get(url)
                if response.status_code >= 400:
                    # The vision host answers a client error for months it never published
                    # (pair listed later, publish lag). Those are data gaps, not failures;
                    # auth, rate-limit and server errors are real and abort the load.
                    absent = 400 <= response.status_code < 500 and response.status_code not in RETRYABLE_STATUSES
                    if absent:
                        missing_months += 1
                        continue
                    raise AppError(
                        "market_data_unavailable",
                        f"Binance dump returned {response.status_code} for {url}.",
                        503,
                    )
                payload = response.content
                cached.write_bytes(payload)
            rows: list[list[Any]] = []
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                for name in archive.namelist():
                    raw = archive.read(name).decode("utf-8")
                    for line in raw.splitlines():
                        parts = line.split(",")
                        if len(parts) < 6 or not parts[0].isdigit():
                            continue
                        rows.append(
                            [
                                _epoch_ms(int(parts[0])),
                                float(parts[1]),
                                float(parts[2]),
                                float(parts[3]),
                                float(parts[4]),
                                float(parts[5]),
                            ]
                        )
            if rows:
                frames.append(normalize_candles(rows))
    finally:
        if owns_client:
            client.close()

    if not frames:
        raise AppError(
            "market_data_unavailable",
            f"No Binance dump data for {symbol} {timeframe} over the last {years:g} years.",
            503,
        )
    frame = pd.concat(frames).sort_index()
    frame = frame[~frame.index.duplicated(keep="last")]
    if missing_months:
        frame.attrs["missing_months"] = missing_months
    return frame


class MT5Client:
    """MetaTrader 5 through the native module (Windows) or an HTTP bridge (Linux/Termux).

    Bridge contract: ``POST <url>`` with ``{"method": "<MT5 function>", "params": {...}}``
    and a JSON ``{"result": <value>}`` reply. ``mt5linux``'s XML-RPC server is compatible
    with the same call names once wrapped (see README).
    """

    def __init__(
        self,
        url: str | None = None,
        token: str | None = None,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.url = url or get_settings().mt5_bridge_url
        self.token = token or get_settings().mt5_bridge_token
        self.timeout = timeout
        self._transport = transport
        self._module = None

    def _load(self):
        if self._module is not None:
            return self._module
        try:  # pragma: no cover - only importable on Windows/Wine
            import MetaTrader5 as mt5  # type: ignore

            self._module = mt5
        except Exception:  # noqa: BLE001 - absence is the normal case on Linux
            self._module = False
        return self._module

    @property
    def native(self) -> bool:
        return bool(self._load())

    @property
    def available(self) -> bool:
        return self.native or bool(self.url)

    def call(self, method: str, **params: Any) -> Any:
        module = self._load()
        if module:
            function = getattr(module, method, None)
            if function is None:
                raise AppError("mt5_method_missing", f"MetaTrader5.{method} is not available.", 500)
            if method == "initialize":
                return function(path=params.get("path"), login=params.get("login"),
                                password=params.get("password"), server=params.get("server"),
                                timeout=params.get("timeout", 60_000), portable=False)
            return function(**params)
        if not self.url:
            raise AppError(
                "mt5_unavailable",
                "MetaTrader 5 is not reachable. Run the bot on Windows with the MetaTrader5 package, "
                "or set ENTAGON_MT5_BRIDGE_URL to an MT5 bridge.",
                409,
            )
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as client:
                response = client.post(
                    self.url,
                    json={"method": method, "params": params},
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            raise AppError("mt5_unavailable", f"MT5 bridge unreachable: {exc}", 503) from exc
        if response.status_code >= 400:
            raise AppError(
                "mt5_bridge_error",
                f"MT5 bridge returned {response.status_code}: {response.text[:200]}",
                502,
            )
        body = response.json()
        if isinstance(body, dict) and body.get("error"):
            raise AppError("mt5_error", str(body["error"])[:300], 502)
        return body.get("result") if isinstance(body, dict) else body


def _mt5_timeframe(timeframe: str) -> int:
    if timeframe not in MT5_TIMEFRAMES:
        raise AppError("invalid_timeframe", f"MT5 supports {', '.join(MT5_TIMEFRAMES)}.", 422)
    return MT5_TIMEFRAMES[timeframe]


def fetch_mt5_candles(
    symbol: str, timeframe: str, count: int = 500, client: MT5Client | None = None
) -> pd.DataFrame:
    client = client or MT5Client()
    settings = get_settings()
    info = client.call(
        "initialize",
        login=settings.mt5_login,
        password=settings.mt5_password,
        server=settings.mt5_server,
        path=settings.mt5_path,
    )
    if info is False:
        raise AppError(
            "mt5_login_failed",
            "MetaTrader 5 refused the terminal/login. Check ENTAGON_MT5_LOGIN, "
            "ENTAGON_MT5_PASSWORD and ENTAGON_MT5_SERVER.",
            502,
        )
    broker_symbol = MT5_SYMBOLS.get(symbol.upper(), symbol.upper())
    if client.call("symbol_select", symbol=broker_symbol, enable=True) is False:
        raise AppError("mt5_symbol_missing", f"Symbol {broker_symbol} is not in Market Watch.", 422)
    rates = client.call(
        "copy_rates_from_pos",
        symbol=broker_symbol,
        timeframe=_mt5_timeframe(timeframe),
        start_pos=0,
        count=int(count),
    )
    if rates is None:
        raise AppError(
            "market_data_unavailable",
            f"MT5 returned no candles for {broker_symbol} ({timeframe}).",
            503,
        )
    rows: list[list[Any]] = []
    for rate in rates:
        if isinstance(rate, dict):
            rows.append(
                [
                    int(rate["time"]) * 1000,
                    rate["open"],
                    rate["high"],
                    rate["low"],
                    rate["close"],
                    rate.get("tick_volume", rate.get("real_volume", 0)),
                ]
            )
        else:
            rows.append([int(rate[0]) * 1000, rate[1], rate[2], rate[3], rate[4], rate[5]])
    return normalize_candles(rows)


def fetch_history(
    platform_id: str,
    symbol: str,
    timeframe: str,
    years: float = 3.0,
    market: str = "spot",
    end: datetime | None = None,
) -> pd.DataFrame:
    """Multi-year history for model training: exchange dumps for crypto, MT5 for forex."""
    if platform_id == "binance":
        return fetch_binance_dump_history(symbol, timeframe, years=years, market=market, end=end)
    if platform_id in CRYPTO_EXCHANGES:
        bars_per_year = int(365 * 24 * 3600 / TIMEFRAME_SECONDS[timeframe])
        return fetch_ccxt_candles(
            CRYPTO_EXCHANGES[platform_id],
            symbol,
            timeframe,
            limit=int(bars_per_year * years),
            since=datetime.now(timezone.utc) - timedelta(days=int(years * 365.25)),
            market=market,
        )
    bars_per_year = int(365 * 24 * 3600 / TIMEFRAME_SECONDS[timeframe])
    return fetch_mt5_candles(symbol, timeframe, count=min(int(bars_per_year * years), 100_000))


def failover_exchanges(platform_id: str) -> list[str]:
    """Exchanges to try after the platform's own feed failed, in configured order."""
    settings = get_settings()
    if platform_id not in CRYPTO_EXCHANGES:
        return []
    primary = CRYPTO_EXCHANGES[platform_id]
    wanted = [e.strip().lower() for e in settings.market_failover_exchanges.split(",") if e.strip()]
    return [e for e in wanted if e in CRYPTO_EXCHANGES and e != primary]


def _with_failover(platform_id: str, load):
    """Run `load(exchange_id)` on the platform, then on each failover venue.

    Failover only covers missing market data (451 geo-block, outage, empty feed); an invalid
    timeframe or a missing symbol is raised as it is, because another venue cannot fix it.
    """
    primary = CRYPTO_EXCHANGES[platform_id]
    errors: list[str] = []
    try:
        frame = load(primary)
        frame.attrs["source"] = primary
        return frame
    except AppError as exc:
        if exc.code not in {"market_data_unavailable", "invalid_symbol", "exchange_error"}:
            raise
        errors.append(f"{primary}: {exc.code}")
    for exchange_id in failover_exchanges(platform_id):
        try:
            frame = load(exchange_id)
            frame.attrs["source"] = exchange_id
            frame.attrs["failover_from"] = primary
            return frame
        except AppError as exc:
            errors.append(f"{exchange_id}: {exc.code}")
        except Exception as exc:  # noqa: BLE001 - a venue being down must not stop the other
            errors.append(f"{exchange_id}: {type(exc).__name__}")
    raise AppError(
        "market_data_unavailable",
        f"No market data for {platform_id} from {', '.join([primary, *failover_exchanges(platform_id)])}. "
        f"Set ENTAGON_MARKET_FAILOVER_EXCHANGES to add a venue. ({'; '.join(errors)})",
        503,
    )


def fetch_live_candles(
    platform_id: str, symbol: str, timeframe: str, limit: int = 500, market: str = "spot"
) -> pd.DataFrame:
    """Recent candles for inference, from the same market the orders will hit.

    When the platform's own public feed is blocked (Binance answers HTTP 451 from some ISPs),
    the same symbol is read from the configured failover venues so the worker keeps trading.
    """
    if platform_id in CRYPTO_EXCHANGES:
        return _with_failover(
            platform_id,
            lambda exchange_id: fetch_ccxt_candles(
                exchange_id, symbol, timeframe, limit=limit, market=market
            ),
        )
    return fetch_mt5_candles(symbol, timeframe, count=limit)


def _ccxt_quote(exchange_id: str, symbol: str, market: str) -> dict[str, Any]:
    try:
        import ccxt
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise AppError("ccxt_missing", "The ccxt package is not installed.", 500) from exc
    options: dict[str, Any] = {"enableRateLimit": True, "timeout": 20_000}
    options["options"] = {"defaultType": "swap" if market != "spot" else "spot"}
    exchange = getattr(ccxt, exchange_id)(options)
    try:
        ticker = exchange.fetch_ticker(symbol)
    except Exception as exc:  # noqa: BLE001 - ccxt raises many subclasses
        raise AppError(
            "market_data_unavailable",
            f"{exchange_id} has no ticker for {symbol}: {exc}",
            503,
            {"exchange": exchange_id, "symbol": symbol},
        ) from exc
    finally:
        close = getattr(exchange, "close", None)
        if callable(close):
            close()
    bid, ask = ticker.get("bid"), ticker.get("ask")
    last = ticker.get("last") or ticker.get("close") or bid or ask
    if not last:
        raise AppError("market_data_unavailable", f"No price for {symbol}.", 503)
    mid = (float(bid) + float(ask)) / 2 if bid and ask else float(last)
    spread_pct = (float(ask) - float(bid)) / mid * 100 if bid and ask and mid else None
    return {
        "last": float(last),
        "bid": float(bid) if bid else None,
        "ask": float(ask) if ask else None,
        "spread_pct": round(spread_pct, 4) if spread_pct is not None else None,
        "exchange": exchange_id,
    }


def fetch_quote(platform_id: str, symbol: str, market: str = "spot") -> dict[str, Any]:
    """Last price plus bid/ask and the spread as a share of mid, with the same failover."""
    if platform_id in CRYPTO_EXCHANGES:
        primary = CRYPTO_EXCHANGES[platform_id]
        errors: list[str] = []
        try:
            return _ccxt_quote(primary, symbol, market)
        except AppError as exc:
            if exc.code not in {"market_data_unavailable"}:
                raise
            errors.append(f"{primary}: {exc.message}")
        venues = failover_exchanges(platform_id)
        for exchange_id in venues:
            try:
                quote = _ccxt_quote(exchange_id, symbol, market)
                quote["failover_from"] = primary
                return quote
            except AppError as exc:
                errors.append(f"{exchange_id}: {exc.message}")
            except Exception as exc:  # noqa: BLE001 - a venue being down must not stop the other
                errors.append(f"{exchange_id}: {type(exc).__name__}")
        raise AppError(
            "market_data_unavailable",
            f"No quote for {symbol} from {', '.join([primary, *venues])}. "
            f"Set ENTAGON_MARKET_FAILOVER_EXCHANGES to add a venue. ({'; '.join(errors)})",
            503,
            {"symbol": symbol, "venues": [primary, *venues]},
        )
    with MT5Client() as client:
        tick = client.call("symbol_info_tick", symbol=symbol)
    if not tick:
        raise AppError("market_data_unavailable", f"MT5 has no tick for {symbol}.", 503)
    bid, ask = tick.get("bid"), tick.get("ask")
    last = tick.get("last") or bid or ask
    mid = (float(bid) + float(ask)) / 2 if bid and ask else float(last)
    spread_pct = (float(ask) - float(bid)) / mid * 100 if bid and ask and mid else None
    return {
        "last": float(last),
        "bid": float(bid) if bid else None,
        "ask": float(ask) if ask else None,
        "spread_pct": round(spread_pct, 4) if spread_pct is not None else None,
        "exchange": "mt5",
    }


def fetch_last_price(platform_id: str, symbol: str, market: str = "spot") -> float:
    """Last traded price for the worker's mark and the paper broker's fills."""
    return float(fetch_quote(platform_id, symbol, market)["last"])
