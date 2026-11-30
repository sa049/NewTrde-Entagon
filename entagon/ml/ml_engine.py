"""Layer 1 of the hybrid brain: XGBoost probability that price rises over the next horizon.

The label answers one question - "will the close h bars from now be above the close now?" -
and the model is scored on a purged, time-ordered split: the oldest `ml_train_fraction`
(80% by default) of the rows are used to fit, and the newest 20% are never seen during
training - they are the out-of-sample test. `h` rows are purged at every boundary so a label
that reaches into the next block cannot leak. The early-stopping slice lives inside the
training block, so the test block stays untouched until scoring. Walk-forward folds report
out-of-sample AUC/accuracy per fold, which is what the API stores with the artifact.

A model "passes" only when it beats both naive forecasts on the test block: AUC above
`ml_gate_min_auc` (0.5 = coin flip) and a lower Brier score than always predicting the
training base rate. Passing models are copied to `model_ai.pkl` next to the metrics file;
`enforce_gate=True` refuses to persist a model that fails.
"""

from __future__ import annotations

import hashlib
import json
import pickle
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from entagon.config import get_settings
from entagon.errors import AppError
from entagon.ml.indicators import FEATURE_COLUMNS, FEATURE_VERSION, build_feature_frame, clean_feature_frame
from entagon.models import ModelArtifact

DEFAULT_PARAMS: dict[str, Any] = {
    "max_depth": 4,
    "learning_rate": 0.05,
    "n_estimators": 300,
    "subsample": 0.8,
    "colsample_bytree": 0.8,
    "min_child_weight": 5,
    "reg_lambda": 1.5,
    "objective": "binary:logistic",
    "eval_metric": "logloss",
    "tree_method": "hist",
    "n_jobs": 4,
    "random_state": 7,
}


@dataclass
class TrainingReport:
    symbol: str
    timeframe: str
    horizon: int
    rows: int
    features: int
    base_rate: float
    metrics: dict[str, Any] = field(default_factory=dict)
    folds: list[dict[str, Any]] = field(default_factory=list)
    model_path: str = ""
    model_version: str = ""
    trained_at: str = ""
    top_features: list[dict[str, Any]] = field(default_factory=list)
    train_fraction: float = 0.8
    accepted: bool = False
    metrics_path: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "horizon": self.horizon,
            "rows": self.rows,
            "features": self.features,
            "base_rate": round(self.base_rate, 4),
            "metrics": self.metrics,
            "folds": self.folds,
            "model_path": self.model_path,
            "model_version": self.model_version,
            "trained_at": self.trained_at,
            "top_features": self.top_features,
            "train_fraction": self.train_fraction,
            "accepted": self.accepted,
            "metrics_path": self.metrics_path,
        }


def make_dataset(
    candles: pd.DataFrame,
    horizon: int = 5,
    feature_version: str = FEATURE_VERSION,
    label_kind: str = "direction",
    regime_multiple: float = 1.0,
) -> pd.DataFrame:
    """Feature frame plus a forward-looking label; the last `horizon` rows are dropped.

    ``direction`` labels a bar 1 when the close h bars later is above the close now. ``regime``
    labels it 1 when the move over that window - up or down - is at least ``regime_multiple``
    ATRs, i.e. a tradeable move happened. The second question is the one the features can
    actually answer; direction on 1h crypto sits at chance level.
    """
    if horizon < 1:
        raise AppError("invalid_horizon", "horizon must be at least 1 candle.", 422)
    if label_kind not in ("direction", "regime"):
        raise AppError("invalid_label", "label_kind must be direction or regime.", 422)
    features = clean_feature_frame(build_feature_frame(candles))
    if features.empty:
        raise AppError(
            "not_enough_data",
            "Not enough candles to compute indicators (need roughly 250+).",
            422,
        )
    forward = features["close"].shift(-horizon)
    dataset = features.copy()
    if label_kind == "regime":
        move = (forward / dataset["close"] - 1).abs()
        threshold = dataset["atr_pct"] * regime_multiple
        dataset["label"] = (move >= threshold).astype("float")
    else:
        dataset["label"] = (forward > dataset["close"]).astype("float")
    dataset.loc[forward.isna(), "label"] = np.nan
    dataset = dataset.dropna(subset=["label"])
    dataset.attrs["feature_version"] = feature_version
    dataset.attrs["horizon"] = horizon
    dataset.attrs["label_kind"] = label_kind
    return dataset


def _fit(params: dict[str, Any], x_train, y_train, x_val, y_val):
    import xgboost as xgb

    model = xgb.XGBClassifier(**params, early_stopping_rounds=40)
    model.fit(x_train, y_train, eval_set=[(x_val, y_val)], verbose=False)
    return model


def _scores(model, x_val, y_val) -> dict[str, float]:
    from sklearn.metrics import (
        accuracy_score,
        brier_score_loss,
        precision_score,
        recall_score,
        roc_auc_score,
    )

    proba = model.predict_proba(x_val)[:, 1]
    predicted = (proba >= 0.5).astype(int)
    single_class = len(np.unique(y_val)) < 2
    return {
        "auc": float(roc_auc_score(y_val, proba)) if not single_class else float("nan"),
        "accuracy": float(accuracy_score(y_val, predicted)),
        "precision": float(precision_score(y_val, predicted, zero_division=0)),
        "recall": float(recall_score(y_val, predicted, zero_division=0)),
        "brier": float(brier_score_loss(y_val, proba)),
        "rows": int(len(y_val)),
    }


def _walk_forward(dataset: pd.DataFrame, horizon: int, params: dict[str, Any], folds: int = 4):
    """Expanding-window folds; each fold trains on everything before the test block."""
    x = dataset[FEATURE_COLUMNS].to_numpy(dtype="float64")
    y = dataset["label"].to_numpy(dtype="int64")
    n = len(x)
    test_size = max(int(n * 0.1), 200)
    results: list[dict[str, Any]] = []
    start = int(n * 0.3)
    for fold in range(folds):
        test_start = n - (folds - fold) * test_size
        if test_start <= start + horizon + 200:
            break
        train_end = test_start - horizon  # purge the overlap
        fold_params = {**params, "n_estimators": 200}
        model = _fit(
            fold_params,
            x[:train_end],
            y[:train_end],
            x[train_end + 1 : test_start],
            y[train_end + 1 : test_start],
        )
        scores = _scores(model, x[test_start:test_start + test_size], y[test_start:test_start + test_size])
        results.append(
            {
                "fold": fold + 1,
                "train_rows": int(train_end),
                "test_rows": scores.pop("rows"),
                "test_from": str(dataset.index[test_start]),
                **{key: round(value, 4) for key, value in scores.items()},
            }
        )
    return results


def _baseline(y_fit, y_test) -> dict[str, float]:
    """Naive forecasts on the test block, the bar a trained model has to clear."""
    base = float(np.mean(y_fit))
    up_share = float(np.mean(y_test))
    constant_brier = float(np.mean((np.asarray(y_test, dtype=float) - base) ** 2))
    return {
        "train_base_rate": round(base, 4),
        "test_up_share": round(up_share, 4),
        "majority_share_test": round(max(up_share, 1.0 - up_share), 4),
        "brier_constant": round(constant_brier, 4),
        "auc_coin_flip": 0.5,
    }


def train_model(
    candles: pd.DataFrame,
    symbol: str,
    timeframe: str,
    horizon: int | None = None,
    params: dict[str, Any] | None = None,
    walk_forward_folds: int = 4,
    persist: bool = True,
    db: Session | None = None,
    user_id=None,
    train_fraction: float | None = None,
    enforce_gate: bool = False,
    label_kind: str | None = None,
) -> TrainingReport:
    settings = get_settings()
    horizon = horizon or settings.ml_horizon
    label_kind = label_kind or settings.ml_label
    train_fraction = settings.ml_train_fraction if train_fraction is None else train_fraction
    if not 0.5 <= train_fraction <= 0.95:
        raise AppError("invalid_train_fraction", "train_fraction must be between 0.5 and 0.95.", 422)
    params = {**DEFAULT_PARAMS, **(params or {})}
    dataset = make_dataset(
        candles,
        horizon=horizon,
        label_kind=label_kind,
        regime_multiple=settings.ml_regime_atr_multiple,
    )
    if len(dataset) < settings.ml_min_rows:
        raise AppError(
            "not_enough_data",
            f"Only {len(dataset)} usable rows; need {settings.ml_min_rows}. Lower "
            "ENTAGON_ML_MIN_ROWS or fetch more history.",
            422,
        )

    x = dataset[FEATURE_COLUMNS].to_numpy(dtype="float64")
    y = dataset["label"].to_numpy(dtype="int64")
    n = len(x)
    train_end = int(n * train_fraction)
    test_start = train_end + horizon  # purge: a training label reaches h bars ahead
    val_size = max(int(train_end * 0.15), 200)
    fit_end = train_end - val_size - horizon
    if fit_end < 500 or n - test_start < 200:
        raise AppError(
            "not_enough_data",
            f"{n} usable rows split {train_fraction:.0%}/{1 - train_fraction:.0%} leave too little "
            "on one side; fetch more history or lower ENTAGON_ML_MIN_ROWS.",
            422,
        )
    # Early stopping uses the tail of the training block; the out-of-sample block is untouched.
    model = _fit(
        params,
        x[:fit_end],
        y[:fit_end],
        x[fit_end + horizon : train_end],
        y[fit_end + horizon : train_end],
    )
    base_rate = float(y[:fit_end].mean())
    holdout = _scores(model, x[test_start:], y[test_start:])
    baseline = _baseline(y[:fit_end], y[test_start:])
    gate = {
        "min_auc": settings.ml_gate_min_auc,
        "auc_clears_floor": bool(holdout["auc"] > settings.ml_gate_min_auc),
        "brier_beats_constant": bool(holdout["brier"] < baseline["brier_constant"]),
        "accuracy_beats_majority": bool(holdout["accuracy"] > baseline["majority_share_test"]),
        "rule": (
            "out-of-sample AUC above min_auc, Brier below the constant base-rate forecast, and "
            "accuracy above the majority-class share of the test block"
        ),
    }
    accepted = bool(
        gate["auc_clears_floor"] and gate["brier_beats_constant"] and gate["accuracy_beats_majority"]
    )
    gate["accepted"] = accepted
    folds = _walk_forward(dataset, horizon, params, folds=walk_forward_folds)

    importance = sorted(
        zip(FEATURE_COLUMNS, model.feature_importances_.tolist()), key=lambda item: item[1], reverse=True
    )[:10]
    trained_at = datetime.now(timezone.utc)
    digest = hashlib.sha256(
        f"{symbol}|{timeframe}|{horizon}|{FEATURE_VERSION}|{dataset.index[0]}|{dataset.index[-1]}|"
        f"{len(dataset)}|{json.dumps(params, sort_keys=True)}".encode()
    ).hexdigest()[:12]
    report = TrainingReport(
        symbol=symbol,
        timeframe=timeframe,
        horizon=horizon,
        rows=n,
        features=len(FEATURE_COLUMNS),
        base_rate=base_rate,
        metrics={
            "split": {
                "train_fraction": round(train_fraction, 4),
                "train_rows": int(train_end),
                "fit_rows": int(fit_end),
                "test_rows": int(n - test_start),
                "purged_rows": int(horizon),
                "train_to": str(dataset.index[train_end - 1]),
                "test_from": str(dataset.index[test_start]),
                "test_to": str(dataset.index[-1]),
            },
            "holdout": {
                key: (round(value, 4) if isinstance(value, float) else value)
                for key, value in holdout.items()
            },
            "baseline": baseline,
            "gate": gate,
            "fold_mean_auc": round(float(np.nanmean([fold["auc"] for fold in folds])), 4) if folds else None,
            "fold_mean_accuracy": round(float(np.nanmean([fold["accuracy"] for fold in folds])), 4) if folds else None,
            "walk_forward_folds": len(folds),
            "threshold": settings.ml_min_confidence,
            "label_kind": label_kind,
        },
        folds=folds,
        model_version=digest,
        trained_at=trained_at.isoformat(),
        top_features=[{"name": name, "importance": round(float(value), 5)} for name, value in importance],
        train_fraction=train_fraction,
        accepted=accepted,
    )

    if persist:
        directory = Path(settings.model_dir) / f"{symbol.replace('/', '')}-{timeframe}-h{horizon}"
        directory.mkdir(parents=True, exist_ok=True)
        brain_path = directory / "model_ai.pkl"
        will_save = accepted or not enforce_gate
        if will_save:
            path = directory / f"{digest}.pkl"
            report.model_path = str(path)
        report.metrics["shipped_model"] = str(brain_path) if accepted else ""
        metrics_path = directory / "metrics.json"
        metrics_path.write_text(json.dumps(report.as_dict(), indent=2, default=str))
        report.metrics_path = str(metrics_path)

        if not accepted and enforce_gate:
            raise AppError(
                "model_rejected",
                f"{symbol} {timeframe} h{horizon} failed out-of-sample validation: AUC "
                f"{holdout['auc']:.3f} (floor {settings.ml_gate_min_auc}), Brier {holdout['brier']:.4f} "
                f"vs constant {baseline['brier_constant']:.4f}, accuracy {holdout['accuracy']:.3f} "
                f"vs majority {baseline['majority_share_test']:.3f}. Nothing was shipped.",
                409,
                {
                    "metrics": json.loads(json.dumps(report.metrics, default=str)),
                    "metrics_path": str(metrics_path),
                },
            )
        if will_save:
            with Path(report.model_path).open("wb") as handle:
                pickle.dump(
                    {
                        "model": model,
                        "features": FEATURE_COLUMNS,
                        "feature_version": FEATURE_VERSION,
                        "horizon": horizon,
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "trained_at": report.trained_at,
                        "train_fraction": train_fraction,
                        "accepted": accepted,
                        "label_kind": label_kind,
                        "metrics": report.metrics,
                    },
                    handle,
                )
            if accepted:
                brain_path.write_bytes(Path(report.model_path).read_bytes())
            if db is not None:
                row = ModelArtifact(
                    user_id=user_id,
                    symbol=symbol,
                    timeframe=timeframe,
                    horizon=horizon,
                    feature_version=FEATURE_VERSION,
                    version=digest,
                    path=report.model_path,
                    metrics=json.loads(json.dumps(report.as_dict(), default=str)),
                    trained_at=trained_at,
                )
                db.add(row)
                db.commit()
    return report


def load_artifact(db: Session, symbol: str, timeframe: str, user_id=None) -> ModelArtifact:
    # `BTC/USDT` and `BTCUSDT` name the same market; both forms must find one model.
    bare = symbol.replace("/", "").replace("-", "").replace("_", "").upper()
    statement = select(ModelArtifact).where(
        func.upper(func.replace(func.replace(ModelArtifact.symbol, "/", ""), "-", "")) == bare,
        ModelArtifact.timeframe == timeframe,
    )
    if user_id is not None:
        statement = statement.where(ModelArtifact.user_id == user_id)
    row = db.scalar(statement.order_by(ModelArtifact.trained_at.desc()).limit(1))
    if row is None:
        raise AppError(
            "model_missing",
            f"No trained model for {symbol} {timeframe}. Run `entagon brain train --symbol {symbol} "
            f"--timeframe {timeframe}` first.",
            409,
        )
    if not Path(row.path).exists():
        raise AppError(
            "model_file_missing",
            f"Model artifact {row.path} is gone. Retrain {symbol} {timeframe}.",
            409,
        )
    return row


def predict(
    model: Any, candles: pd.DataFrame, features: list[str], label_kind: str = "direction"
) -> dict[str, Any]:
    """Probability of the trained label on the latest bar.

    ``direction`` models answer "will the close be higher in h bars"; their positive class is
    up. ``regime`` models answer "will a move of at least one ATR happen in h bars"; both
    sides are governed by that same probability, exposed as ``probability_tradeable``.
    """
    frame = clean_feature_frame(build_feature_frame(candles))
    if frame.empty:
        raise AppError("not_enough_data", "Not enough candles for inference (need 250+).", 422)
    latest = frame.iloc[-1]
    vector = latest[features].to_numpy(dtype="float64").reshape(1, -1)
    probability_up = float(model.predict_proba(vector)[0, 1])
    if label_kind == "regime":
        probability_down = None
        probability_tradeable = probability_up
    else:
        probability_down = 1 - probability_up
        probability_tradeable = max(probability_up, probability_down)
    return {
        "label_kind": label_kind,
        "probability_up": round(probability_up, 4),
        "probability_down": round(probability_down, 4) if probability_down is not None else None,
        "probability_tradeable": round(probability_tradeable, 4),
        "bar_time": str(frame.index[-1]),
        "close": float(latest["close"]),
        "features": {
            name: round(float(latest[name]), 6)
            for name in (
                "ret_1",
                "ret_24",
                "rsi_14",
                "atr_pct",
                "adx_14",
                "bb_percent_b",
                "macd_hist_pct",
                "volume_z",
            )
        },
    }


def run_prediction(db: Session, symbol: str, timeframe: str, candles: pd.DataFrame, user_id=None) -> dict[str, Any]:
    artifact = load_artifact(db, symbol, timeframe, user_id=user_id)
    with Path(artifact.path).open("rb") as handle:
        bundle = pickle.load(handle)
    result = predict(
        bundle["model"], candles, bundle["features"], label_kind=bundle.get("label_kind", "direction")
    )
    result.update(
        {
            "model_version": artifact.version,
            "model_metrics": artifact.metrics.get("metrics", {}),
            "horizon": artifact.horizon,
            "trained_at": artifact.trained_at.isoformat(),
        }
    )
    return result
