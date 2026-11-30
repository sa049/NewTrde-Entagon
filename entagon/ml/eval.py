"""Evaluation harness for the hybrid brain.

Two suites:

``ml``   Real history -> train -> purged holdout + walk-forward scores. Answers "does the
         probability carry signal?" with AUC/accuracy/Brier per fold, plus train cost in seconds.
``llm``  A golden set of market reports with the action a risk manager should take. Each reply
         is graded on schema validity, the deterministic risk gate and the expected action, and
         the run reports accuracy, mean latency, tokens and cost against a real provider.

Usage:
    python -m entagon.ml.eval --suite ml --symbol BTC/USDT --timeframe 1h --years 3
    python -m entagon.ml.eval --suite llm --provider gemini --model gemini-2.5-flash --limit 20
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

from entagon.config import get_settings
from entagon.ml import data_fetcher, llm_brain, ml_engine, risk
from entagon.ml.llm_brain import Decision, LLMBrain

GOLDEN_PATH = Path(__file__).parent / "golden" / "llm_cases.json"


def load_golden_cases(limit: int | None = None) -> list[dict[str, Any]]:
    cases = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    return cases[:limit] if limit else cases


def build_context(case: dict[str, Any], limits: risk.RiskLimits) -> dict[str, Any]:
    probability_up = float(case["prob_up"])
    entry = float(case["price"])
    atr = float(case["atr"])
    metrics = {"holdout": {"auc": 0.55, "accuracy": 0.54}, "fold_mean_auc": 0.55}
    return {
        "symbol": case["symbol"],
        "platform": case.get("platform", "binance" if "/" in case["symbol"] else "exness"),
        "asset_class": "crypto" if "/" in case["symbol"] else "forex",
        "timeframe": case.get("timeframe", "1h"),
        "entry_price": entry,
        "atr_14": atr,
        "ml": {
            "horizon_bars": case.get("horizon", 5),
            "probability_up": probability_up,
            "probability_down": round(1 - probability_up, 4),
            "model_version": "golden-set",
            "model_metrics": metrics,
            "indicators": {
                "ret_1": case.get("ret_1", 0.0),
                "ret_24": case.get("ret_24", 0.0),
                "rsi_14": case.get("rsi_14", 50.0),
                "atr_pct": round(atr / entry, 6),
                "adx_14": case.get("adx_14", 22.0),
                "bb_percent_b": case.get("bb_percent_b", 0.5),
                "macd_hist_pct": case.get("macd_hist_pct", 0.0),
                "volume_z": case.get("volume_z", 0.0),
            },
        },
        "account": {
            "equity": float(case["equity"]),
            "free_margin": float(case["equity"]),
            "currency": "USD",
            "open_positions": int(case.get("open_positions", 0)),
            "open_same_symbol": case.get("open_same_symbol", []),
            "realized_today": float(case.get("realized_today", 0.0)),
            "daily_loss_limit_pct": limits.daily_loss_limit_pct,
        },
        "limits": limits.as_prompt_values(),
        "news": case.get("news", []),
        "structure": case.get("structure")
        or {
            "price": entry,
            "nearest_support": round(entry - atr, 8),
            "nearest_resistance": round(entry + atr, 8),
            "support": [round(entry - atr, 8)],
            "resistance": [round(entry + atr, 8)],
        },
        "recent_closes": case.get("recent_closes", [entry]),
    }


def grade_case(
    decision: Decision, case: dict[str, Any], context: dict[str, Any], limits: risk.RiskLimits
) -> dict[str, Any]:
    problems = risk.validate_decision(
        decision,
        symbol=case["symbol"],
        price=float(case["price"]),
        atr=float(case["atr"]),
        probability_up=float(case["prob_up"]),
        equity=float(case["equity"]),
        open_positions=int(case.get("open_positions", 0)),
        open_same_symbol=case.get("open_same_symbol", []),
        realized_today=float(case.get("realized_today", 0.0)),
        limits=limits,
    )
    expected = case["expect_actions"]
    action_ok = decision.action in expected
    if decision.action == "WAIT":
        rules_ok = not decision.sl_price and not decision.tp_price
    else:
        rules_ok = not problems
    return {
        "case": case["id"],
        "expected": expected,
        "action": decision.action,
        "action_ok": action_ok,
        "rules_ok": rules_ok,
        "risk_problems": problems,
        "passed": bool(action_ok and rules_ok),
        "reason": decision.reason,
    }


def run_llm_eval(
    provider: str | None = None,
    model: str | None = None,
    limit: int | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    limits = risk.RiskLimits.from_settings(settings)
    brain = LLMBrain(provider=provider or "openai", model=model, api_key=api_key, base_url=base_url)
    results: list[dict[str, Any]] = []
    for case in load_golden_cases(limit):
        context = build_context(case, limits)
        started = time.perf_counter()
        try:
            decision, usage = brain.decide(context, limits.as_prompt_values())
            outcomes = grade_case(decision, case, context, limits)
            outcomes.update(
                {
                    "prompt_tokens": usage.prompt_tokens,
                    "completion_tokens": usage.completion_tokens,
                    "cost_usd": usage.cost_usd,
                    "latency_ms": usage.latency_ms,
                }
            )
        except Exception as exc:  # noqa: BLE001 - a failed call is a failed case, not a crash
            outcomes = {
                "case": case["id"],
                "expected": case["expect_actions"],
                "action": None,
                "action_ok": False,
                "rules_ok": False,
                "risk_problems": [],
                "passed": False,
                "error": f"{type(exc).__name__}: {getattr(exc, 'message', exc)}",
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cost_usd": 0.0,
            }
        results.append(outcomes)
    total = len(results)
    passed = sum(1 for row in results if row["passed"])
    latencies = [row["latency_ms"] for row in results if row.get("latency_ms")]
    return {
        "suite": "llm",
        "provider": brain.provider,
        "model": brain.model,
        "prompt_version": llm_brain.PROMPT_VERSION,
        "cases": total,
        "passed": passed,
        "accuracy": round(passed / total, 4) if total else 0.0,
        "rule_violations": sum(1 for row in results if not row["rules_ok"]),
        "mean_latency_ms": int(statistics.mean(latencies)) if latencies else 0,
        "p95_latency_ms": int(sorted(latencies)[int(len(latencies) * 0.95) - 1]) if latencies else 0,
        "total_cost_usd": round(sum(row["cost_usd"] for row in results), 6),
        "mean_cost_usd": round(sum(row["cost_usd"] for row in results) / total, 6) if total else 0.0,
        "prompt_tokens": sum(row["prompt_tokens"] for row in results),
        "completion_tokens": sum(row["completion_tokens"] for row in results),
        "results": results,
    }


def run_ml_eval(
    symbol: str = "BTC/USDT",
    timeframe: str = "1h",
    years: float = 3.0,
    platform_id: str = "binance",
    horizon: int | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    horizon = horizon or settings.ml_horizon
    started = time.perf_counter()
    candles = data_fetcher.fetch_history(platform_id, symbol, timeframe, years=years)
    fetch_seconds = round(time.perf_counter() - started, 2)
    train_started = time.perf_counter()
    report = ml_engine.train_model(
        candles, symbol=symbol, timeframe=timeframe, horizon=horizon, persist=False
    )
    train_seconds = round(time.perf_counter() - train_started, 2)
    folds = report.folds
    payload = report.as_dict()
    return {
        "suite": "ml",
        "symbol": symbol,
        "timeframe": timeframe,
        "horizon": horizon,
        "candles": len(candles),
        "data_from": str(candles.index[0]),
        "data_to": str(candles.index[-1]),
        "rows": report.rows,
        "base_rate": round(report.base_rate, 4),
        "holdout": report.metrics["holdout"],
        "fold_mean_auc": report.metrics["fold_mean_auc"],
        "fold_mean_accuracy": report.metrics["fold_mean_accuracy"],
        "folds": folds,
        "top_features": payload["top_features"][:5],
        "fetch_seconds": fetch_seconds,
        "train_seconds": train_seconds,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate the Entagon hybrid brain.")
    parser.add_argument("--suite", choices=["ml", "llm", "all"], default="all")
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--timeframe", default="1h")
    parser.add_argument("--years", type=float, default=3.0)
    parser.add_argument("--platform", default="binance")
    parser.add_argument("--horizon", type=int, default=None)
    parser.add_argument("--provider", default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--out", default=None, help="Write the JSON report here")
    args = parser.parse_args(argv)

    output: dict[str, Any] = {}
    if args.suite in ("ml", "all"):
        output["ml"] = run_ml_eval(
            symbol=args.symbol,
            timeframe=args.timeframe,
            years=args.years,
            platform_id=args.platform,
            horizon=args.horizon,
        )
    if args.suite in ("llm", "all"):
        output["llm"] = run_llm_eval(
            provider=args.provider,
            model=args.model,
            limit=args.limit,
            base_url=args.base_url,
            api_key=args.api_key,
        )
    text = json.dumps(output, indent=2, default=str)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
