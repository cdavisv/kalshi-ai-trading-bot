"""Weather ML station model: parsing, features, training guard, live blend."""

from __future__ import annotations

import math
import random
from datetime import date, timedelta
from typing import Any, Dict

import numpy as np
import pytest

from src.data.weather_stations import KALSHI_WEATHER_STATIONS, station_local_today
from src.ml import weather_model as wm
from tests.test_weather_adapter import FakeWeatherDataClient, _config, _temperature_event

pytestmark = pytest.mark.skipif(not wm._SKLEARN_AVAILABLE, reason="scikit-learn not installed")

NYC = KALSHI_WEATHER_STATIONS["NY"]


def _synthetic_history(key: str, *, days: int, bias: float, noise: float, seed: int) -> wm.StationHistory:
    """Forecasts that run ``bias`` degrees too cold, plus noise."""
    rng = random.Random(seed)
    start = date(2025, 1, 1)
    observed: wm.Daily = {}
    forecasts: Dict[int, wm.Daily] = {lead: {} for lead in range(0, wm.ARCHIVE_LEADS + 1)}
    for i in range(days):
        day = start + timedelta(days=i)
        truth_high = 60 + 20 * math.sin(2 * math.pi * i / 365.25) + rng.gauss(0, 4)
        truth_low = truth_high - 15
        observed[day.isoformat()] = {"high": round(truth_high), "low": round(truth_low)}
        for lead in forecasts:
            err = rng.gauss(0, noise * (1 + 0.2 * lead))
            forecasts[lead][day.isoformat()] = {"high": truth_high - bias + err, "low": truth_low - bias + err}
    return wm.StationHistory(key, observed, forecasts)


def test_parse_acis_drops_missing_values() -> None:
    payload = {"data": [["2026-01-01", "45", "35"], ["2026-01-02", "M", "T"], ["bad"]]}
    parsed = wm.parse_acis(payload)
    assert parsed["2026-01-01"] == {"high": 45.0, "low": 35.0}
    assert parsed["2026-01-02"] == {"high": None, "low": None}
    assert len(parsed) == 2


def test_parse_previous_runs_aggregates_by_local_day_and_lead() -> None:
    times = [f"2026-01-01T{h:02d}:00" for h in range(24)] + [f"2026-01-02T{h:02d}:00" for h in range(5)]
    payload = {"hourly": {
        "time": times,
        "temperature_2m": [30 + h for h in range(24)] + [10] * 5,
        "temperature_2m_previous_day1": [28 + h for h in range(24)] + [None] * 5,
    }}
    parsed = wm.parse_previous_runs(payload)
    assert parsed[0]["2026-01-01"] == {"high": 53.0, "low": 30.0}
    assert parsed[1]["2026-01-01"] == {"high": 51.0, "low": 28.0}
    assert "2026-01-02" not in parsed[0]  # only 5 hours: too thin to call a daily extreme


def test_gaussian_bucket_probabilities_sum_to_one() -> None:
    edges = [None, 68.5, 70.5, 72.5, None]
    total = sum(wm.gaussian_bucket_probability(70.0, 2.0, lo, hi) for lo, hi in zip(edges[:-1], edges[1:]))
    assert total == pytest.approx(1.0, abs=1e-9)
    assert wm.gaussian_bucket_probability(70.0, 2.0, 68.5, 70.5) > wm.gaussian_bucket_probability(70.0, 2.0, 72.5, None)


def test_features_use_only_information_known_on_the_issue_day() -> None:
    hist = _synthetic_history("NY", days=120, bias=0.0, noise=1.0, seed=1)
    target = date(2025, 3, 15)
    base = wm.feature_vector(observed=hist.observed, forecasts=hist.forecasts, target=target, kind="high", lead=3, station_index=0)
    # Changing anything observed on or after the issue day must not move the features.
    for back in range(0, 4):
        hist.observed[(target - timedelta(days=back)).isoformat()] = {"high": 999.0, "low": -999.0}
    after = wm.feature_vector(observed=hist.observed, forecasts=hist.forecasts, target=target, kind="high", lead=3, station_index=0)
    assert base == after


def test_model_learns_station_bias_and_passes_validation() -> None:
    histories = [
        _synthetic_history("NY", days=500, bias=3.0, noise=1.0, seed=2),
        _synthetic_history("CHI", days=500, bias=-2.0, noise=1.0, seed=3),
    ]
    model = wm.train_from_history(histories)
    high = model.kinds["high"]
    assert high.validated
    assert high.metrics["model"]["mae"] < high.metrics["baseline"]["mae"]
    assert high.metrics["model"]["crps"] < high.metrics["baseline"]["crps"]

    hist = histories[0]
    target = date(2026, 4, 1)
    feats = wm.feature_vector(observed=hist.observed, forecasts=hist.forecasts, target=target, kind="high", lead=2, station_index=model.station_index["NY"])
    mu, sigma = model.predict("high", feats)
    assert mu - feats[0] == pytest.approx(3.0, abs=0.8)  # recovers the +3F cold bias
    assert 0.8 <= sigma < 4.0


def test_unvalidated_model_is_never_used_for_predictions() -> None:
    # Errors are pure noise, far wider than any error bar: there is nothing to learn.
    rng = np.random.default_rng(5)
    n = 1200
    X = np.column_stack([rng.normal(60, 10, n), rng.integers(1, 6, n), np.zeros((n, 7)), np.zeros(n)])
    y = rng.normal(0, 30, n)
    days = [(date(2025, 1, 1) + timedelta(days=i // 5)).isoformat() for i in range(n)]
    kind = wm.train_kind(X, y, days, ["NY"] * n)
    model = wm.WeatherMLModel(kinds={"high": kind}, station_index={"NY": 0})
    # Whatever the verdict, it must follow the scores, and a failed model must stay silent.
    assert kind.validated == (
        kind.metrics["model"]["crps"] < kind.metrics["baseline"]["crps"]
        and kind.metrics["model"]["bin_log_loss"] < kind.metrics["baseline"]["bin_log_loss"]
    )
    kind.validated = False
    assert model.predict("high", list(X[0])) is None


def test_too_little_history_never_validates() -> None:
    model = wm.train_from_history([_synthetic_history("NY", days=40, bias=3.0, noise=1.0, seed=4)])
    assert not model.kinds["high"].validated
    assert model.predict("high", [70.0] * len(wm.FEATURE_NAMES)) is None


async def test_predictor_skips_same_day_and_stale_models() -> None:
    model = wm.train_from_history([_synthetic_history("NY", days=500, bias=3.0, noise=1.0, seed=6)])
    predictor = wm.WeatherMLPredictor(model)
    today = date(2026, 3, 1)
    assert await predictor.predict(NYC, today, "high", 0, today=today) is None  # lead 0 is not modelled
    model.trained_ts -= 90 * 86400
    assert await predictor.predict(NYC, today + timedelta(days=2), "high", 2, today=today) is None


class _FakePredictor:
    def __init__(self, mu: float, sigma: float) -> None:
        self.mu, self.sigma, self.calls = mu, sigma, []

    async def predict(self, station: Any, target: date, kind: str, lead_days: int, *, today=None):
        self.calls.append((station.station_id, target, kind, lead_days))
        return {"mu": self.mu, "sigma": self.sigma, "forecast": self.mu - 1.0, "correction": 1.0, "lead_days": lead_days, "kind": kind}


async def test_adapter_blends_ml_probability_and_keeps_buckets_coherent() -> None:
    from src.data.weather_adapter import WeatherAdapter

    target = station_local_today(NYC) + timedelta(days=2)
    members = [70.2, 70.8, 71.3, 70.5, 69.9, 71.0, 70.4, 70.9, 70.6, 70.1]

    plain = await WeatherAdapter(data_client=FakeWeatherDataClient(members=members), config=_config()).fetch_context(_temperature_event(target))
    fake_ml = _FakePredictor(mu=74.0, sigma=1.5)  # ML says clearly warmer than the ensemble
    blended = await WeatherAdapter(
        data_client=FakeWeatherDataClient(members=members), config=_config(ml_enabled=True, ml_blend_weight=0.5), ml_predictor=fake_ml,
    ).fetch_context(_temperature_event(target))

    assert fake_ml.calls and fake_ml.calls[0][0] == "KNYC" and fake_ml.calls[0][3] == 2
    event = blended["signals"]["event_ticker"]
    p_plain = plain["signals"]["market_probabilities"][f"{event}-T72"]["model_yes_probability"]
    p_blend = blended["signals"]["market_probabilities"][f"{event}-T72"]["model_yes_probability"]
    assert p_blend > p_plain + 0.2  # pulled toward the ML model's warmer call
    assert blended["signals"]["forecast"]["ml_model"]["mu"] == 74.0
    notes = blended["signals"]["market_probabilities"][f"{event}-T72"]["diagnostics"]["notes"]
    assert any("ML station model" in n for n in notes)
    assert plain["signals"]["forecast"]["ml_model"] is None


async def test_adapter_ignores_ml_on_the_settlement_day() -> None:
    from src.data.weather_adapter import WeatherAdapter

    target = station_local_today(NYC)
    fake_ml = _FakePredictor(mu=90.0, sigma=1.0)
    await WeatherAdapter(
        data_client=FakeWeatherDataClient(members=[70.0, 70.5, 71.0, 70.2, 70.8, 70.4, 70.6, 70.9]),
        config=_config(ml_enabled=True, ml_blend_weight=0.5), ml_predictor=fake_ml,
    ).fetch_context(_temperature_event(target))
    assert fake_ml.calls == []


async def test_live_prediction_reads_the_same_forecast_run_as_training() -> None:
    """Live scoring must use previous_day{lead}, not key 0, or `revision` is always zero."""
    model = wm.train_from_history([_synthetic_history("NY", days=500, bias=3.0, noise=1.0, seed=7)])
    predictor = wm.WeatherMLPredictor(model)
    today = date(2026, 3, 1)
    target = today + timedelta(days=2)
    iso = target.isoformat()
    observed = {(today - timedelta(days=d)).isoformat(): {"high": 60.0, "low": 40.0} for d in range(1, 34)}
    forecasts = {
        0: {iso: {"high": 70.0, "low": 50.0}},  # the archive back-fills future days from the latest run
        1: {iso: {"high": 70.0, "low": 50.0}},
        2: {iso: {"high": 70.0, "low": 50.0}},  # today's run for a day two days out
        3: {iso: {"high": 66.0, "low": 48.0}},  # yesterday's run
    }

    async def recent(key, station, day):
        return observed, forecasts

    predictor._recent = recent  # type: ignore[method-assign]
    seen = {}
    real = wm.feature_vector

    def spy(**kwargs):
        seen["features"] = real(**kwargs)
        return seen["features"]

    wm.feature_vector, original = spy, wm.feature_vector
    try:
        result = await predictor.predict(NYC, target, "high", 2, today=today)
    finally:
        wm.feature_vector = original
    assert result is not None and result["forecast"] == 70.0
    assert seen["features"][wm.FEATURE_NAMES.index("revision")] == pytest.approx(4.0)


async def test_predictor_backs_off_after_a_data_source_failure() -> None:
    model = wm.train_from_history([_synthetic_history("NY", days=500, bias=3.0, noise=1.0, seed=8)])
    predictor = wm.WeatherMLPredictor(model)
    calls = []

    async def broken(key, station, day):
        calls.append(key)
        raise RuntimeError("ACIS down")

    predictor._recent = broken  # type: ignore[method-assign]
    today = date(2026, 3, 1)
    for _ in range(3):
        assert await predictor.predict(NYC, today + timedelta(days=2), "high", 2, today=today) is None
    assert len(calls) == 1
