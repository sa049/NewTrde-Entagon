"""Telegram report of an executed decision, with the LLM's reason.

Sending is best effort: a missing token, a blocked network or a Telegram outage returns a status
instead of raising, so a filled order is never rolled back by a notification problem. The bot
token is part of the request URL, so no exception text, URL or response body is ever returned or
logged from here - only the exception class name.
"""

from __future__ import annotations

from typing import Any

import httpx

from entagon.config import Settings, get_settings

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"
MAX_TEXT = 4000


def _money(value: Any) -> str:
    try:
        return f"{float(value):,.2f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(value)


def _ratio(entry: Any, stop: Any, target: Any) -> str:
    try:
        risk = abs(float(entry) - float(stop))
        reward = abs(float(target) - float(entry))
        return f"1:{reward / risk:.2f}" if risk else "n/a"
    except (TypeError, ValueError, ZeroDivisionError):
        return "n/a"


def format_trade_report(order: dict[str, Any]) -> str:
    """Plain-text report (no parse_mode, so no escaping bugs with symbols or HTML in reasons)."""
    action = str(order.get("action") or order.get("side") or "").upper()
    reason = " ".join(str(order.get("reason") or "no reason given").split())
    protection = order.get("protection") or {}
    protection_text = (
        f"{protection.get('status')} ({protection.get('mode')})"
        if isinstance(protection, dict) and protection.get("mode")
        else str(protection.get("status") if isinstance(protection, dict) else protection or "none")
    )
    lines = [
        f"ENTAGON {action} {order.get('symbol')} {order.get('timeframe')}",
        f"env {order.get('environment')} · {order.get('platform_id')} · order {order.get('order_id') or '-'}",
        f"qty {order.get('quantity')} @ {_money(order.get('entry_price'))}",
        f"SL {_money(order.get('sl_price'))} · TP {_money(order.get('tp_price'))} "
        f"· R:R {_ratio(order.get('entry_price'), order.get('sl_price'), order.get('tp_price'))}",
        f"risk {order.get('risk_pct')}% of {_money(order.get('equity'))} {order.get('currency') or ''}".rstrip(),
        f"protection {protection_text}",
        f"model {order.get('provider') or '-'}/{order.get('model') or '-'}",
        f"Reason: {reason}",
    ]
    return "\n".join(line for line in lines if line.strip())[:MAX_TEXT]


def notify_trade(order: dict[str, Any], *, settings: Settings | None = None) -> dict[str, Any]:
    """Send the fill report. Returns {'status': 'sent'|'skipped'|'failed', 'detail': ...}."""
    cfg = settings or get_settings()
    token = (cfg.telegram_bot_token or "").strip()
    chat = (cfg.telegram_chat_id or "").strip()
    if not token or not chat:
        return {"status": "skipped", "detail": "telegram not configured"}
    text = format_trade_report(order)
    try:
        with httpx.Client(timeout=cfg.telegram_timeout_seconds) as client:
            response = client.post(
                TELEGRAM_API.format(token=token),
                json={"chat_id": chat, "text": text, "disable_web_page_preview": True},
            )
        response.raise_for_status()
    except Exception as exc:  # noqa: BLE001 - notification failure must never affect the trade
        return {"status": "failed", "detail": type(exc).__name__}
    return {"status": "sent", "detail": "telegram"}
