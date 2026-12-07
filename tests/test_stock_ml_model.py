"""Stock ML score: features, walk-forward report, persistence, agent wiring."""

import math
import random

from src.ml import stock_model
from src.ml.stock_model import FEATURES, MIN_HISTORY, StockMLModel, compute_features, train


def _series(n, drift, seed, start=100.0):
    rng = random.Random(seed)
    out, price = [], start
    for i in range(n):
        price *= 1.0 + drift + rng.gauss(0, 0.01)
        out.append((1_000_000 + i * 86_400, price))
    return out


def _history(symbols=12, n=900):
    history = {"SPY": _series(n, 0.0003, seed=1)}
    for i in range(symbols):
        history[f"S{i}"] = _series(n, 0.0002 + 0.0001 * (i % 3), seed=10 + i)
    return history


def test_features_need_enough_history_and_are_finite():
    closes = [row[1] for row in _series(MIN_HISTORY + 5, 0.0005, seed=3)]
    bench = [row[1] for row in _series(MIN_HISTORY + 5, 0.0003, seed=4)]
    assert compute_features(closes[: MIN_HISTORY - 1], bench[: MIN_HISTORY - 1]) is None
    feats = compute_features(closes, bench)
    assert feats is not None and len(feats) == len(FEATURES)
    assert all(math.isfinite(v) for v in feats)


def test_train_reports_held_out_results_and_does_not_claim_skill_on_noise():
    model = train(_history(), "SPY", now=123.0)
    assert model is not None and model.is_trained
    report = model.report
    assert report["test_rows"] > 100 and 0.0 <= report["auc"] <= 1.0
    assert report["test_from"] > 0 and report["rows"] > report["test_rows"]
    # Pure random walks carry no signal: the held-out AUC must sit near a coin flip.
    assert abs(report["auc"] - 0.5) < 0.08
    score = model.predict([c for _, c in _history()["S0"]], [c for _, c in _history()["SPY"]])
    assert score is not None and 0.0 < score < 1.0


def test_train_refuses_tiny_datasets():
    assert train({"SPY": _series(300, 0.0003, 1), "A": _series(300, 0.0003, 2)}, "SPY") is None


def test_model_round_trips_through_disk_and_rejects_other_feature_sets(tmp_path):
    model = train(_history(), "SPY", now=123.0)
    path = str(tmp_path / "model.json")
    model.save(path)
    stock_model.reset_model_cache()
    loaded = stock_model.get_model(path)
    assert loaded is not None and loaded.weights == model.weights and loaded.trained_ts == 123.0
    assert stock_model.get_model(str(tmp_path / "missing.json")) is None
    payload = model.to_dict() | {"features": ["something_else"]}
    assert StockMLModel.from_dict(payload) is None
    assert stock_model.describe(None) == {"trained": False}
    assert stock_model.describe(loaded)["has_skill"] == loaded.has_skill
