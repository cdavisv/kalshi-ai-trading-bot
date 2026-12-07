"""Stock ML score: chance a stock beats the benchmark over the next two weeks.

A small, dependency-light model (standardised logistic regression in numpy)
trained on daily bars. It reads the same price history the rule-based sleeves
use and turns it into one number per symbol, ``P(beats SPY over the next
``HORIZON`` trading days)``.

Honesty rules, mirroring the weather model:

* The model is validated walk-forward: fitted on the earlier part of history
  and scored on the later part, with an embargo so labels do not leak.
* ``has_skill`` is only true when the held-out period shows it (AUC and the
  top-quintile excess return both clear a floor). The dashboard prints the
  held-out numbers next to the score so a weak model is visible as weak.
* The score is advisory. It is recorded with every watch-list review and every
  buy so reviewers can see it, but it does not move money on its own.
"""

from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

DEFAULT_MODEL_PATH = os.path.join("logs", "stock_ml_model.json")
HORIZON = 10          # trading days the label looks ahead
MIN_HISTORY = 260     # bars needed before a feature row exists
SAMPLE_EVERY = 5      # use every 5th day so overlapping labels are thinned
EMBARGO = HORIZON     # days dropped between the fit and held-out periods
MIN_AUC = 0.52
FEATURES = (
    "mom_6m", "ret_1m", "ret_1w", "dist_200d", "dist_50d",
    "rsi2", "rsi14", "vol_1m", "rel_3m", "market_trend",
)


def _sma(values: Sequence[float], n: int) -> float:
    return float(sum(values[-n:]) / n)


def _rsi(values: Sequence[float], n: int) -> float:
    window = values[-(n + 1):]
    gains = losses = 0.0
    for prev, cur in zip(window, window[1:]):
        change = cur - prev
        if change >= 0:
            gains += change
        else:
            losses -= change
    if gains + losses == 0:
        return 50.0
    return 100.0 * gains / (gains + losses)


def compute_features(closes: Sequence[float], bench: Sequence[float]) -> Optional[List[float]]:
    """Features for the last bar of ``closes``; ``bench`` is the benchmark aligned to the same days."""
    if len(closes) < MIN_HISTORY or len(bench) < MIN_HISTORY:
        return None
    last = closes[-1]
    if last <= 0 or closes[-148] <= 0 or closes[-22] <= 0 or closes[-6] <= 0 or closes[-64] <= 0 or bench[-64] <= 0:
        return None
    daily = [closes[i] / closes[i - 1] - 1.0 for i in range(len(closes) - 20, len(closes)) if closes[i - 1] > 0]
    vol = float(np.std(daily)) if len(daily) >= 10 else 0.0
    return [
        closes[-22] / closes[-148] - 1.0,          # 6-month momentum, skipping the last month
        last / closes[-22] - 1.0,                  # last month
        last / closes[-6] - 1.0,                   # last week
        last / _sma(closes, 200) - 1.0,            # distance from the 200-day average
        last / _sma(closes, 50) - 1.0,             # distance from the 50-day average
        _rsi(closes, 2) / 100.0,
        _rsi(closes, 14) / 100.0,
        vol,
        (last / closes[-64] - 1.0) - (bench[-1] / bench[-64] - 1.0),  # 3-month strength vs the benchmark
        1.0 if bench[-1] >= _sma(bench, 200) else 0.0,
    ]


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -30.0, 30.0)))


def _fit_logistic(x: np.ndarray, y: np.ndarray, *, l2: float = 1.0, steps: int = 400, lr: float = 0.3) -> Tuple[np.ndarray, float]:
    weights = np.zeros(x.shape[1])
    bias = 0.0
    n = float(len(y))
    for _ in range(steps):
        p = _sigmoid(x @ weights + bias)
        err = p - y
        weights -= lr * ((x.T @ err) / n + l2 * weights / n)
        bias -= lr * float(err.mean())
    return weights, bias


def _auc(scores: np.ndarray, labels: np.ndarray) -> float:
    pos = int(labels.sum())
    neg = len(labels) - pos
    if pos == 0 or neg == 0:
        return 0.5
    order = np.argsort(scores, kind="mergesort")
    ranks = np.empty(len(scores))
    sorted_scores = scores[order]
    i = 0
    while i < len(scores):
        j = i
        while j + 1 < len(scores) and sorted_scores[j + 1] == sorted_scores[i]:
            j += 1
        ranks[order[i:j + 1]] = (i + j) / 2.0 + 1.0
        i = j + 1
    return float((ranks[labels == 1].sum() - pos * (pos + 1) / 2.0) / (pos * neg))


@dataclass
class StockMLModel:
    mean: List[float] = field(default_factory=list)
    scale: List[float] = field(default_factory=list)
    weights: List[float] = field(default_factory=list)
    bias: float = 0.0
    trained_ts: float = 0.0
    report: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_trained(self) -> bool:
        return len(self.weights) == len(FEATURES)

    @property
    def has_skill(self) -> bool:
        return bool(self.report.get("has_skill"))

    def predict(self, closes: Sequence[float], bench: Sequence[float]) -> Optional[float]:
        if not self.is_trained:
            return None
        feats = compute_features(closes, bench)
        if feats is None:
            return None
        z = (np.asarray(feats) - np.asarray(self.mean)) / np.asarray(self.scale)
        return float(_sigmoid(np.asarray([z @ np.asarray(self.weights) + self.bias]))[0])

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": 1, "features": list(FEATURES), "horizon_days": HORIZON,
            "mean": self.mean, "scale": self.scale, "weights": self.weights, "bias": self.bias,
            "trained_ts": self.trained_ts, "report": self.report,
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> Optional["StockMLModel"]:
        if payload.get("version") != 1 or list(payload.get("features") or []) != list(FEATURES):
            return None
        return cls(
            mean=[float(v) for v in payload["mean"]], scale=[float(v) for v in payload["scale"]],
            weights=[float(v) for v in payload["weights"]], bias=float(payload["bias"]),
            trained_ts=float(payload.get("trained_ts") or 0.0), report=dict(payload.get("report") or {}),
        )

    def save(self, path: str = DEFAULT_MODEL_PATH) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=2))
        os.replace(tmp, target)

    @classmethod
    def load(cls, path: str = DEFAULT_MODEL_PATH) -> Optional["StockMLModel"]:
        try:
            return cls.from_dict(json.loads(Path(path).read_text()))
        except (OSError, ValueError, KeyError, TypeError):
            return None


def build_dataset(history: Dict[str, Sequence[Tuple[int, float]]], benchmark: str) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Rows of (features, label, excess return, day) from ``{symbol: [(day_ts, close), ...]}``."""
    bench_by_day = {int(ts): float(close) for ts, close in history.get(benchmark, [])}
    xs: List[List[float]] = []
    ys: List[float] = []
    excess: List[float] = []
    days: List[int] = []
    for symbol, series in history.items():
        if symbol == benchmark:
            continue
        aligned = [(int(ts), float(close), bench_by_day[int(ts)]) for ts, close in series if int(ts) in bench_by_day]
        closes = [row[1] for row in aligned]
        bench = [row[2] for row in aligned]
        for i in range(MIN_HISTORY - 1, len(aligned) - HORIZON, SAMPLE_EVERY):
            feats = compute_features(closes[: i + 1], bench[: i + 1])
            if feats is None or closes[i] <= 0 or bench[i] <= 0:
                continue
            fwd = closes[i + HORIZON] / closes[i] - 1.0
            fwd_bench = bench[i + HORIZON] / bench[i] - 1.0
            xs.append(feats)
            ys.append(1.0 if fwd > fwd_bench else 0.0)
            excess.append(fwd - fwd_bench)
            days.append(aligned[i][0])
    return np.asarray(xs, dtype=float), np.asarray(ys, dtype=float), np.asarray(excess, dtype=float), np.asarray(days, dtype=np.int64)


def train(history: Dict[str, Sequence[Tuple[int, float]]], benchmark: str = "SPY", *, now: Optional[float] = None) -> Optional[StockMLModel]:
    """Fit on all history and attach a walk-forward (held-out) report. None when there is too little data."""
    x, y, excess, days = build_dataset(history, benchmark)
    if len(y) < 500:
        return None
    order = np.argsort(days, kind="mergesort")
    x, y, excess, days = x[order], y[order], excess[order], days[order]
    unique_days = np.unique(days)
    split_day = unique_days[int(len(unique_days) * 0.7)]
    embargo_day = split_day + EMBARGO * 86400 * 7 // 5
    fit_mask = days < split_day
    test_mask = days >= embargo_day

    def standardise(train_x: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        mean = train_x.mean(axis=0)
        scale = train_x.std(axis=0)
        scale[scale < 1e-9] = 1.0
        return mean, scale

    report: Dict[str, Any] = {"rows": int(len(y)), "symbols": len([s for s in history if s != benchmark]), "horizon_days": HORIZON}
    if fit_mask.sum() >= 300 and test_mask.sum() >= 100:
        mean, scale = standardise(x[fit_mask])
        w, b = _fit_logistic((x[fit_mask] - mean) / scale, y[fit_mask])
        p = _sigmoid(((x[test_mask] - mean) / scale) @ w + b)
        y_test, ex_test = y[test_mask], excess[test_mask]
        base = float(y_test.mean())
        cut_hi = np.quantile(p, 0.8)
        cut_lo = np.quantile(p, 0.2)
        top, bottom = p >= cut_hi, p <= cut_lo
        auc = _auc(p, y_test)
        top_excess = float(ex_test[top].mean()) if top.any() else 0.0
        report.update({
            "test_rows": int(test_mask.sum()),
            "test_from": int(days[test_mask].min()),
            "test_to": int(days[test_mask].max()),
            "auc": round(auc, 4),
            "brier": round(float(np.mean((p - y_test) ** 2)), 4),
            "brier_baseline": round(float(np.mean((base - y_test) ** 2)), 4),
            "base_rate": round(base, 4),
            "top_quintile_hit_rate": round(float(y_test[top].mean()) if top.any() else 0.0, 4),
            "top_quintile_excess": round(top_excess, 5),
            "bottom_quintile_excess": round(float(ex_test[bottom].mean()) if bottom.any() else 0.0, 5),
            "has_skill": bool(auc >= MIN_AUC and top_excess > 0),
        })
    else:
        report.update({"has_skill": False, "note": "not enough history for a held-out test"})

    mean, scale = standardise(x)
    w, b = _fit_logistic((x - mean) / scale, y)
    report["weights"] = {name: round(float(value), 4) for name, value in zip(FEATURES, w)}
    return StockMLModel(
        mean=[float(v) for v in mean], scale=[float(v) for v in scale], weights=[float(v) for v in w], bias=float(b),
        trained_ts=float(now if now is not None else time.time()), report=report,
    )


_cache: Dict[str, Tuple[float, Optional[StockMLModel]]] = {}


def get_model(path: str = DEFAULT_MODEL_PATH) -> Optional[StockMLModel]:
    """Load the saved model, re-reading it only when the file changes."""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    cached = _cache.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    model = StockMLModel.load(path)
    _cache[path] = (mtime, model)
    return model


def reset_model_cache() -> None:
    _cache.clear()


def describe(model: Optional[StockMLModel]) -> Dict[str, Any]:
    """Compact status for the dashboard and for reviewers."""
    if model is None or not model.is_trained:
        return {"trained": False}
    age_days = (time.time() - model.trained_ts) / 86400.0 if model.trained_ts else None
    report = model.report
    return {
        "trained": True,
        "trained_ts": model.trained_ts,
        "age_days": None if age_days is None or not math.isfinite(age_days) else round(age_days, 2),
        "has_skill": model.has_skill,
        "horizon_days": HORIZON,
        "auc": report.get("auc"),
        "base_rate": report.get("base_rate"),
        "top_quintile_hit_rate": report.get("top_quintile_hit_rate"),
        "top_quintile_excess": report.get("top_quintile_excess"),
        "bottom_quintile_excess": report.get("bottom_quintile_excess"),
        "test_rows": report.get("test_rows"),
        "rows": report.get("rows"),
        "symbols": report.get("symbols"),
    }
