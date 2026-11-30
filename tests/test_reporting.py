"""Fill reporting: the Telegram message and the portable trade_history.csv ledger."""

import csv

import httpx
import pytest

from entagon.config import Settings
from entagon.services import notifier, trade_history

ORDER = {
    "environment": "paper",
    "platform_id": "binance",
    "symbol": "BTC/USDT",
    "timeframe": "1h",
    "action": "BUY",
    "side": "buy",
    "quantity": 0.015,
    "entry_price": 61234.5,
    "sl_price": 60100.0,
    "tp_price": 63900.0,
    "risk_pct": 0.5,
    "equity": 10000.0,
    "currency": "USDT",
    "order_id": "abc-123",
    "provider": "gemini",
    "model": "gemini-2.5-flash",
    "protection": {"status": "attached", "mode": "native"},
    "reason": "P(up)=0.71, price above EMA200 with RSI 58 and 0.4 ATR of room to resistance.\nSecond line.",
}


def test_report_carries_levels_ratio_protection_and_reason():
    text = notifier.format_trade_report(ORDER)
    assert "ENTAGON BUY BTC/USDT 1h" in text
    assert "qty 0.015 @ 61,234.5" in text
    assert "SL 60,100 · TP 63,900 · R:R 1:2.35" in text
    assert "risk 0.5% of 10,000 USDT" in text
    assert "protection attached (native)" in text
    assert "model gemini/gemini-2.5-flash" in text
    assert "Second line" in text and "\n" not in text.split("Reason: ")[1].strip()


def test_missing_telegram_config_skips_without_a_request(monkeypatch):
    def explode(*args, **kwargs):
        raise AssertionError("no HTTP call may be made when Telegram is not configured")

    monkeypatch.setattr(httpx, "Client", explode)
    quiet = Settings(telegram_bot_token=None, telegram_chat_id=None)
    assert notifier.notify_trade(ORDER, settings=quiet)["status"] == "skipped"


def test_telegram_errors_are_reported_without_leaking_the_token(monkeypatch):
    class Failing:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None):
            raise httpx.ConnectError(f"Connection refused: {url} token=secret-token")

    monkeypatch.setattr(httpx, "Client", Failing)
    cfg = Settings(telegram_bot_token="secret-token", telegram_chat_id="42")
    result = notifier.notify_trade(ORDER, settings=cfg)
    assert result == {"status": "failed", "detail": "ConnectError"}
    assert "secret-token" not in str(result)


def test_send_posts_the_report_to_the_bot_api(monkeypatch):
    seen = {}

    class Ok:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None):
            seen["url"], seen["json"] = url, json
            return httpx.Response(200, request=httpx.Request("POST", url), json={"ok": True})

    monkeypatch.setattr(httpx, "Client", Ok)
    cfg = Settings(telegram_bot_token="123:abc", telegram_chat_id="42")
    assert notifier.notify_trade(ORDER, settings=cfg)["status"] == "sent"
    assert seen["url"] == "https://api.telegram.org/bot123:abc/sendMessage"
    assert seen["json"]["chat_id"] == "42"
    assert "ENTAGON BUY BTC/USDT 1h" in seen["json"]["text"]


def test_ledger_writes_one_header_and_one_row_per_trade(tmp_path):
    path = tmp_path / "nested" / "trade_history.csv"
    trade_history.append_trade(ORDER, path=path)
    trade_history.append_trade({**ORDER, "symbol": "ETH/USDT", "reason": "WAIT"}, path=path)

    raw = path.read_text(encoding="utf-8").splitlines()
    assert raw[0].startswith("time,environment,platform_id,symbol")
    assert len(raw) == 3
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["symbol"] for row in rows] == ["BTC/USDT", "ETH/USDT"]
    assert rows[0]["sl_price"] == "60100.0" and rows[0]["risk_pct"] == "0.5"
    assert rows[0]["reason"].endswith("Second line.")  # newlines folded into one cell
    assert rows[1]["side"] == "buy"


def test_ledger_falls_back_to_the_configured_path(monkeypatch, tmp_path):
    target = tmp_path / "history.csv"
    monkeypatch.setattr(
        trade_history, "get_settings", lambda: Settings(trade_history_path=str(target))
    )
    assert trade_history.append_trade(ORDER) == target
    assert target.exists()


def test_ledger_write_error_raises_for_the_caller_to_report(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("not a directory", encoding="utf-8")
    with pytest.raises(OSError):
        trade_history.append_trade(ORDER, path=blocker / "trade_history.csv")
