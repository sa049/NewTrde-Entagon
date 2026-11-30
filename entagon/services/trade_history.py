"""Append-only `trade_history.csv`: one row per filled order, next to the trained model.

The database stays the source of truth; this file is the portable ledger the operator reads on
Termux or opens in a spreadsheet. A write failure is reported to the caller, never raised into
the trade path.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from entagon.config import get_settings

COLUMNS = (
    "time",
    "environment",
    "platform_id",
    "symbol",
    "timeframe",
    "action",
    "side",
    "quantity",
    "entry_price",
    "sl_price",
    "tp_price",
    "risk_pct",
    "equity",
    "currency",
    "order_id",
    "position_id",
    "provider",
    "model",
    "protection",
    "reason",
)


def _clean(value: Any) -> Any:
    """One CSV cell: no line breaks, so every trade is exactly one row."""
    if isinstance(value, dict):
        return " ".join(f"{k}={v}" for k, v in value.items())
    text = "" if value is None else str(value)
    return " ".join(text.split())


def append_trade(entry: dict[str, Any], *, path: str | Path | None = None) -> Path:
    """Append one row, writing the header when the file is new. Returns the file path."""
    target = Path(path or get_settings().trade_history_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    row = {key: _clean(entry.get(key)) for key in COLUMNS}
    row["time"] = row["time"] or datetime.now(timezone.utc).isoformat(timespec="seconds")
    fresh = not target.exists() or target.stat().st_size == 0
    with target.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        if fresh:
            writer.writeheader()
        writer.writerow(row)
    return target
