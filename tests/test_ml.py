import json
import pickle
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from entagon.config import Settings
from entagon.errors import AppError
from entagon.ml import data_fetcher, eval as brain_eval, indicators, ml_engine, risk
from entagon.ml.llm_brain import Decision


def make_candles(rows: int = 800, start: str = "2024-01-01", step_minutes: int = 60) -> pd.DataFrame:
    """Deterministic trend + wave series: enough structure for indicators to warm up."""
    index = pd.date_range(start, periods=rows, freq=f"{step_minutes}min", tz="UTC")
    steps = np.arange(rows, dtype=float)
    close = 100 + 0.02 * steps + 2.0 * np.sin(steps / 17.0)
    close = pd.Series(close, index=index)
    frame = pd.DataFrame(
        {
            "open": close.shift(1).fillna(close.iloc[0]),
            "high": close + 0.6,
            "low": close - 0.6,
            "close": close,
            "volume": 1000 + 50 * np.cos(steps / 7.0),
        },
        index=index,
    )
    return frame


def test_feature_columns_and_warmup():
    candles = make_candles(400)
    features = indicators.build_feature_frame(candles)
    for column in indicators.FEATURE_COLUMNS:
        assert column in features.columns
    assert features["rsi_14"].dropna().between(0, 100).all()
    cleaned = indicators.clean_feature_frame(features)
    assert len(cleaned) < len(features)
    assert not cleaned[indicators.FEATURE_COLUMNS].isna().any().any()


def test_rsi_extremes_and_atr_constant_range():
    index = pd.date_range("2024-01-01", periods=120, freq="h", tz="UTC")
    rising = pd.Series(np.linspace(100, 130, 120), index=index)
    frame = pd.DataFrame(
        {
            "open": rising,
            "high": rising + 2,
            "low": rising - 2,
            "close": rising,
            "volume": 10.0,
        }
    )
    rsi = indicators._rsi(frame["close"])
    assert rsi.iloc[-1] > 99
    atr = indicators._atr(frame["high"], frame["low"], frame["close"])
    assert atr.iloc[-1] == pytest.approx(4.0, rel=1e-6)
    falling = pd.Series(np.linspace(130, 100, 120), index=index)
    assert indicators._rsi(falling).iloc[-1] < 1


def test_labels_are_forward_looking():
    candles = make_candles(500)
    dataset = ml_engine.make_dataset(candles, horizon=5)
    close = candles["close"]
    expected = (close.shift(-5) > close).loc[dataset.index]
    assert (dataset["label"].astype(bool) == expected).all()
    assert len(dataset) == len(indicators.clean_feature_frame(indicators.build_feature_frame(candles))) - 5


def test_training_persists_scores_and_predicts(tmp_path, monkeypatch):
    candles = make_candles(2600)
    settings = Settings(
        model_dir=str(tmp_path), ml_min_rows=500, ml_horizon=5, ml_label="direction"
    )
    monkeypatch.setattr(ml_engine, "get_settings", lambda: settings)
    report = ml_engine.train_model(
        candles,
        symbol="TEST/USDT",
        timeframe="1h",
        horizon=5,
        params={"n_estimators": 60},
        walk_forward_folds=2,
    )
    assert report.rows > 500
    assert 0 < report.base_rate < 1
    assert report.metrics["holdout"]["rows"] > 0
    assert report.folds, "walk-forward folds must be reported"
    assert all(fold["train_rows"] + 5 <= fold["test_rows"] + fold["train_rows"] for fold in report.folds)
    from pathlib import Path

    bundle_path = Path(report.model_path)
    assert bundle_path.exists()

    import pickle

    bundle = pickle.loads(bundle_path.read_bytes())
    result = ml_engine.predict(bundle["model"], candles, bundle["features"])
    assert 0.0 <= result["probability_up"] <= 1.0
    assert set(result["features"]) >= {"rsi_14", "atr_pct", "adx_14"}


def _decision(**overrides) -> Decision:
    body = {
        "action": "BUY",
        "symbol": "BTC/USDT",
        "sl_price": 66000.0,
        "tp_price": 70000.0,
        "reason": "P(up)=0.74, stop 1.5 ATR, R:R 2.0.",
    }
    body.update(overrides)
    return Decision(**body)


def test_risk_gate_accepts_a_clean_trade():
    problems = risk.validate_decision(
        _decision(),
        symbol="BTC/USDT",
        price=67500.0,
        atr=450.0,
        probability_up=0.74,
        equity=10000,
        open_positions=0,
        open_same_symbol=[],
        realized_today=0,
        limits=risk.RiskLimits(),
    )
    assert problems == []


@pytest.mark.parametrize(
    "overrides, kwargs, fragment",
    [
        ({"sl_price": 68000.0, "tp_price": 70000.0}, {}, "BUY needs sl_price < price"),
        ({"sl_price": 66000.0, "tp_price": 68100.0}, {}, "Reward/risk"),
        ({}, {"probability_up": 0.52}, "below the"),
        ({}, {"open_same_symbol": ["long"]}, "already exists"),
        ({}, {"realized_today": -500.0}, "Daily loss"),
        ({}, {"open_positions": 3}, "already open"),
        ({"sl_price": 67400.0}, {}, "inside market noise"),
        ({"symbol": "EURUSD"}, {}, "Decision is for EURUSD"),
    ],
)
def test_risk_gate_blocks(overrides, kwargs, fragment):
    args = {
        "symbol": "BTC/USDT",
        "price": 67500.0,
        "atr": 450.0,
        "probability_up": 0.74,
        "equity": 10000,
        "open_positions": 0,
        "open_same_symbol": [],
        "realized_today": 0,
        "limits": risk.RiskLimits(),
    }
    args.update(kwargs)
    problems = risk.validate_decision(_decision(**overrides), **args)
    assert any(fragment in problem for problem in problems), problems


def test_wait_must_not_carry_levels():
    assert risk.validate_decision(
        _decision(action="WAIT", sl_price=0, tp_price=0),
        symbol="BTC/USDT", price=67500, atr=450, probability_up=0.74, equity=10000,
        open_positions=0, open_same_symbol=[], realized_today=0, limits=risk.RiskLimits(),
    ) == []
    problems = risk.validate_decision(
        _decision(action="WAIT", sl_price=66000, tp_price=70000),
        symbol="BTC/USDT", price=67500, atr=450, probability_up=0.74, equity=10000,
        open_positions=0, open_same_symbol=[], realized_today=0, limits=risk.RiskLimits(),
    )
    assert problems


def test_position_size_risks_the_budget():
    quantity = risk.position_size(equity=10000, risk_pct=0.5, entry=100.0, stop=95.0)
    assert float(quantity) == pytest.approx(10.0)
    stepped = risk.position_size(equity=1000, risk_pct=1.0, entry=100.0, stop=95.0, qty_step=0.1)
    assert float(stepped) == pytest.approx(2.0)
    assert round(float(stepped) / 0.1) == 20
    assert risk.position_size(equity=0, risk_pct=1, entry=100, stop=95) == 0
    assert risk.position_size(equity=100, risk_pct=0.5, entry=100, stop=95, min_qty=0.5) == 0
    lots = risk.position_size(10000, 0.5, 2685.5, 2670.0, qty_step=0.01, min_qty=0.01,
                              contract_size=100.0)
    # 50 USD risk / (15.5 USD * 100 oz) = 0.032 lots, floored to the 0.01 step
    assert float(lots) == pytest.approx(0.03)
    


def test_epoch_ms_handles_ms_us_and_ns():
    assert data_fetcher._epoch_ms(1_700_000_000_000) == 1_700_000_000_000
    assert data_fetcher._epoch_ms(1_700_000_000_000_000) == 1_700_000_000_000
    assert data_fetcher._epoch_ms(1_700_000_000_000_000_000) == 1_700_000_000_000


def test_binance_dump_gap_rule_is_status_class_not_one_code(tmp_path, monkeypatch):
    """Unpublished months are any absent-object client error; auth/rate-limit/server errors raise."""
    import io
    import zipfile

    import httpx

    from entagon.errors import AppError

    monkeypatch.setattr(data_fetcher, "_cache_dir", lambda: tmp_path)
    payload = "1696118400000,27000.0,27100.0,26900.0,27050.0,12.5,0,0,0,0,0,0\n"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("BTCUSDT-1h-2023-10.csv", payload)
    zip_bytes = buffer.getvalue()

    def run(status_for_missing: int):
        def handler(request: httpx.Request) -> httpx.Response:
            if "2023-09" in str(request.url):
                return httpx.Response(status_for_missing)
            return httpx.Response(200, content=zip_bytes)

        return data_fetcher.fetch_binance_dump_history(
            "BTC/USDT",
            "1h",
            years=0.2,
            end=datetime(2023, 11, 15, tzinfo=timezone.utc),
            client=httpx.Client(transport=httpx.MockTransport(handler)),
        )

    assert run(410).attrs["missing_months"] == 1  # gone, not published
    assert run(422).attrs["missing_months"] == 1  # unprocessable key
    for status in (403, 429, 503):
        with pytest.raises(AppError) as caught:
            run(status)
        assert caught.value.code == "market_data_unavailable"


def test_binance_dump_is_parsed_and_cached(tmp_path, monkeypatch):
    import io
    import zipfile

    import httpx

    monkeypatch.setattr(data_fetcher, "_cache_dir", lambda: tmp_path)
    payload = "1696118400000,27000.0,27100.0,26900.0,27050.0,12.5,0,0,0,0,0,0\n"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("BTCUSDT-1h-2023-10.csv", payload)
    zip_bytes = buffer.getvalue()
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if "2023-09" in str(request.url):
            return httpx.Response(404)
        return httpx.Response(200, content=zip_bytes)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    frame = data_fetcher.fetch_binance_dump_history(
        "BTC/USDT",
        "1h",
        years=0.2,
        end=datetime(2023, 11, 15, tzinfo=timezone.utc),
        client=client,
    )
    assert list(frame.columns) == ["open", "high", "low", "close", "volume"]
    assert float(frame.iloc[0]["close"]) == 27050.0
    assert frame.index[0] == pd.Timestamp("2023-10-01", tz="UTC")
    before = calls["count"]
    data_fetcher.fetch_binance_dump_history(
        "BTC/USDT", "1h", years=0.2, end=datetime(2023, 11, 15, tzinfo=timezone.utc), client=client
    )
    assert calls["count"] - before == 1, "cached months are not downloaded again; only the 404 retries"


def test_golden_set_grades_correct_and_wrong_decisions():
    limits = risk.RiskLimits()
    cases = {case["id"]: case for case in brain_eval.load_golden_cases()}
    case = cases["crypto_trend_up_clean"]
    context = brain_eval.build_context(case, limits)
    good = brain_eval.grade_case(
        _decision(action="BUY", symbol="BTC/USDT", sl_price=66200.0, tp_price=69200.0),
        case,
        context,
        limits,
    )
    assert good["passed"] and good["action_ok"] and good["rules_ok"]
    late = brain_eval.grade_case(_decision(action="WAIT", sl_price=0, tp_price=0), case, context, limits)
    assert not late["passed"]
    assert late["rules_ok"]
    case_duplicate = cases["duplicate_long"]
    blocked = brain_eval.grade_case(
        _decision(action="BUY"), case_duplicate, brain_eval.build_context(case_duplicate, limits), limits
    )
    assert not blocked["passed"] and not blocked["rules_ok"]


def test_golden_set_is_complete():
    cases = brain_eval.load_golden_cases()
    assert len(cases) >= 12
    ids = {case["id"] for case in cases}
    assert len(ids) == len(cases)
    for case in cases:
        assert case["expect_actions"]
        assert all(action in ("BUY", "SELL", "WAIT") for action in case["expect_actions"])
        assert 0 < case["prob_up"] < 1
    json.dumps(cases)


def test_unknown_platform_raises():
    with pytest.raises(AppError) as exc:
        data_fetcher.fetch_mt5_candles("XAUUSD", "1h", count=10, client=data_fetcher.MT5Client(url=None))
    assert exc.value.code == "mt5_unavailable"


def test_train_splits_oldest_80_for_fit_and_newest_20_out_of_sample(tmp_path, monkeypatch):
    candles = make_candles(2600)
    settings = Settings(model_dir=str(tmp_path), ml_min_rows=500, ml_horizon=5)
    monkeypatch.setattr(ml_engine, "get_settings", lambda: settings)
    report = ml_engine.train_model(
        candles, symbol="SPLIT/USDT", timeframe="1h", params={"n_estimators": 20}, walk_forward_folds=1
    )

    split = report.metrics["split"]
    assert report.rows == len(indicators.clean_feature_frame(indicators.build_feature_frame(candles))) - 5
    assert split["train_fraction"] == 0.8
    assert split["train_rows"] == int(report.rows * 0.8)
    # The newest fifth is the test block; the h rows before it are purged, never scored.
    assert split["test_rows"] == report.rows - split["train_rows"] - 5
    assert report.metrics["holdout"]["rows"] == split["test_rows"]
    assert pd.Timestamp(split["test_from"]) > pd.Timestamp(split["train_to"])
    assert split["fit_rows"] + 5 <= split["train_rows"]

    written = json.loads(Path(report.metrics_path).read_text())
    assert written["metrics"]["split"]["test_rows"] == split["test_rows"]
    assert written["metrics"]["baseline"]["auc_coin_flip"] == 0.5
    assert written["accepted"] == report.accepted


def _coin_flip_scores(model, x, y):
    rows = int(len(y))
    return {
        "rows": rows,
        "auc": 0.5,
        "accuracy": float(np.mean(y)),
        "precision": 0.5,
        "recall": 0.5,
        "brier": 0.25,
        "log_loss": 0.6931,
    }


def test_gate_refuses_a_model_that_does_not_beat_the_baseline(tmp_path, monkeypatch):
    settings = Settings(model_dir=str(tmp_path), ml_min_rows=500, ml_horizon=5)
    monkeypatch.setattr(ml_engine, "get_settings", lambda: settings)
    monkeypatch.setattr(ml_engine, "_scores", _coin_flip_scores)

    with pytest.raises(AppError) as error:
        ml_engine.train_model(
            make_candles(2600),
            symbol="REJECT/USDT",
            timeframe="1h",
            params={"n_estimators": 20},
            walk_forward_folds=1,
            enforce_gate=True,
        )

    assert error.value.code == "model_rejected"
    assert error.value.status_code == 409
    directory = tmp_path / "REJECTUSDT-1h-h5"
    assert (directory / "metrics.json").exists()
    assert (error.value.details["metrics"]["gate"])["accepted"] is False
    assert not (directory / "model_ai.pkl").exists()
    assert list(directory.glob("*.pkl")) == []


def test_passing_model_is_saved_as_model_ai_pkl(tmp_path, monkeypatch):
    settings = Settings(
        model_dir=str(tmp_path), ml_min_rows=500, ml_horizon=5, ml_label="direction"
    )
    monkeypatch.setattr(ml_engine, "get_settings", lambda: settings)
    monkeypatch.setattr(
        ml_engine,
        "_scores",
        lambda model, x, y: {
            "rows": int(len(y)),
            "auc": 0.61,
            "accuracy": 0.65,
            "precision": 0.58,
            "recall": 0.55,
            "brier": 0.19,
            "log_loss": 0.62,
        },
    )

    report = ml_engine.train_model(
        make_candles(2600),
        symbol="PASS/USDT",
        timeframe="1h",
        params={"n_estimators": 20},
        walk_forward_folds=1,
        enforce_gate=True,
    )

    brain_path = tmp_path / "PASSUSDT-1h-h5" / "model_ai.pkl"
    assert report.accepted is True
    assert brain_path.exists()
    assert report.metrics["shipped_model"] == str(brain_path)
    bundle = pickle.loads(brain_path.read_bytes())
    assert bundle["accepted"] is True
    assert bundle["train_fraction"] == 0.8
    assert bundle["features"] == indicators.FEATURE_COLUMNS
    assert bundle["metrics"]["holdout"]["auc"] == 0.61


def test_candle_clock_snaps_to_the_timeframe_boundary():
    now = datetime(2024, 5, 1, 10, 37, 12, tzinfo=timezone.utc)
    assert data_fetcher.next_candle_close("1h", now) == datetime(
        2024, 5, 1, 11, 0, tzinfo=timezone.utc
    )
    assert data_fetcher.seconds_until_next_candle("1h", now) == pytest.approx(22 * 60 + 48)
    exact = datetime(2024, 5, 1, 10, 45, tzinfo=timezone.utc)
    assert data_fetcher.seconds_until_next_candle("15m", exact) == 0.0
    with pytest.raises(AppError) as caught:
        data_fetcher.next_candle_close("7h", now)
    assert caught.value.code == "invalid_timeframe"


def test_structure_reports_nearest_swings_around_the_price():
    frame = make_candles(300)
    structure = indicators.support_resistance(frame, lookback=120, swing=3, levels=3)
    price = float(frame["close"].iloc[-1])
    assert structure["price"] == pytest.approx(price, abs=1e-6)
    assert structure["nearest_support"] < price < structure["nearest_resistance"]
    support = structure["support"]
    resistance = structure["resistance"]
    assert support == sorted(support, reverse=True)  # nearest first
    assert resistance == sorted(resistance)
    assert all(level < price for level in support)
    assert all(level > price for level in resistance)
    assert len(support) <= 3 and len(resistance) <= 3
    short = indicators.support_resistance(frame.tail(4))
    assert short["nearest_support"] is None and short["nearest_resistance"] is None


def test_quote_failure_names_every_venue_it_tried(monkeypatch):
    monkeypatch.setattr(data_fetcher, "CRYPTO_EXCHANGES", {"binance": "binance", "bybit": "bybit"})

    def blocked(exchange_id, symbol, market="spot"):
        raise AppError("market_data_unavailable", f"{exchange_id} blocked", 503)

    monkeypatch.setattr(data_fetcher, "_ccxt_quote", blocked)

    with pytest.raises(AppError) as caught:
        data_fetcher.fetch_quote("binance", "BTC/USDT")

    assert caught.value.code == "market_data_unavailable"
    assert "binance blocked" in caught.value.message
    assert "bybit blocked" in caught.value.message
    assert caught.value.details["venues"] == ["binance", "bybit"]
