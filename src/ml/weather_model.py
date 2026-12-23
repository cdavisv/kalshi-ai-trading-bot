"""
Weather ML model: learns each settlement station's forecast error from history.

What it does
------------
Kalshi temperature markets settle on the official NWS climate report for one
station (Central Park, Midway, ...). A raw model forecast for that grid cell
is systematically off for the instrument itself: some stations run warm on
sunny days, forecasts revise in a predictable direction, error grows with
lead time and with how big a swing is forecast. This module learns those
patterns:

* **Truth**: official daily max/min per station from the NOAA Regional Climate
  Centers' ACIS service (the same record the climate report is built from).
* **Forecasts as they were issued**: Open-Meteo's previous-runs archive, which
  keeps what the model predicted 1..6 days ahead for every past hour.
* **Model**: gradient-boosted trees predict the forecast's error (observed
  minus forecast) and two quantile models bound it, giving a calibrated
  ``N(mu, sigma)`` for the settlement value at each lead time.

Honesty guard (same convention as ``outcome_model``): the model is validated
on the most recent slice of history it never trained on. It must beat the
plain forecast with the pipeline's fixed error bars on both CRPS and the log
loss of the realized 1-degree bin; otherwise ``validated`` is false for that
kind (high/low) and the live pipeline ignores it.

Lead 0 (same-day) is deliberately not modelled: the archive's "lead 0" is an
analysis that already saw the day, and intraday markets are better served by
the observed running max/min the adapter already conditions on.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import pickle
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

try:  # scikit-learn is optional; without it the model simply is not available.
    from sklearn.ensemble import HistGradientBoostingRegressor  # type: ignore

    _SKLEARN_AVAILABLE = True
except Exception:  # pragma: no cover - depends on environment
    HistGradientBoostingRegressor = None  # type: ignore
    _SKLEARN_AVAILABLE = False

ACIS_URL = "https://data.rcc-acis.org/StnData"
PREVIOUS_RUNS_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"

DEFAULT_MODEL_PATH = os.path.join("logs", "weather_ml_model.pkl")
DEFAULT_REPORT_PATH = os.path.join("logs", "weather_ml_report.json")

KINDS = ("high", "low")
MIN_LEAD, MAX_LEAD = 1, 5
ARCHIVE_LEADS = MAX_LEAD + 1  # one extra so the longest lead still has a revision
FEATURE_NAMES = (
    "forecast",          # the forecast daily extreme (deg F)
    "lead_days",
    "revision",          # this forecast minus the one issued a day earlier
    "diurnal_range",     # forecast high minus forecast low
    "doy_sin",
    "doy_cos",
    "bias_7d",           # mean (observed - day-ahead forecast), last 7 days
    "bias_30d",
    "swing_from_last",   # forecast minus the last observed value
    "station_index",
)
SIGMA_FLOOR_F = 0.8
MIN_TRAIN_ROWS = 400
_SQRT_PI = math.sqrt(math.pi)

Daily = Dict[str, Dict[str, Optional[float]]]  # iso date -> {"high": x, "low": y}


# --------------------------------------------------------------------- maths
def _norm_cdf(z: np.ndarray) -> np.ndarray:
    return 0.5 * (1.0 + np.vectorize(math.erf)(np.asarray(z, dtype=float) / math.sqrt(2.0)))


def gaussian_crps(mu: np.ndarray, sigma: np.ndarray, observed: np.ndarray) -> np.ndarray:
    """Continuous ranked probability score of N(mu, sigma) (lower is better)."""
    sigma = np.maximum(np.asarray(sigma, dtype=float), 1e-6)
    z = (np.asarray(observed, dtype=float) - np.asarray(mu, dtype=float)) / sigma
    pdf = np.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)
    return sigma * (z * (2.0 * _norm_cdf(z) - 1.0) + 2.0 * pdf - 1.0 / _SQRT_PI)


def bin_log_loss(mu: np.ndarray, sigma: np.ndarray, observed: np.ndarray) -> np.ndarray:
    """-log P(the whole-degree bin that verified) under N(mu, sigma)."""
    sigma = np.maximum(np.asarray(sigma, dtype=float), 1e-6)
    obs = np.asarray(observed, dtype=float)
    p = _norm_cdf((obs + 0.5 - mu) / sigma) - _norm_cdf((obs - 0.5 - mu) / sigma)
    return -np.log(np.clip(p, 1e-6, 1.0))


def gaussian_bucket_probability(mu: float, sigma: float, lower: Optional[float], upper: Optional[float]) -> float:
    """P(lower < X <= upper) under N(mu, sigma); ``None`` means unbounded."""
    sigma = max(float(sigma), 1e-6)

    def cdf(x: float) -> float:
        return 0.5 * (1.0 + math.erf((x - mu) / (sigma * math.sqrt(2.0))))

    hi = 1.0 if upper is None else cdf(float(upper))
    lo = 0.0 if lower is None else cdf(float(lower))
    return max(0.0, min(1.0, hi - lo))


def baseline_sigma(lead_days: float, *, base: float = 1.6, per_day: float = 0.5, floor: float = 1.2) -> float:
    """The fixed error-bar schedule the deterministic pipeline uses."""
    return max(floor, base + per_day * max(0.0, float(lead_days)))


# ---------------------------------------------------------------- data fetch
def _to_float(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def parse_acis(payload: Mapping[str, Any]) -> Daily:
    """ACIS ``StnData`` rows -> {date: {"high", "low"}} (missing values dropped)."""
    out: Daily = {}
    for row in payload.get("data") or []:
        if not isinstance(row, (list, tuple)) or len(row) < 3:
            continue
        out[str(row[0])] = {"high": _to_float(row[1]), "low": _to_float(row[2])}
    return out


def aggregate_hourly(times: Sequence[str], values: Sequence[Any], *, min_hours: int = 20) -> Daily:
    """Hourly local-time series -> daily max/min, skipping thin days."""
    buckets: Dict[str, List[float]] = {}
    for stamp, value in zip(times, values):
        v = _to_float(value)
        if v is None:
            continue
        buckets.setdefault(str(stamp)[:10], []).append(v)
    return {
        day: {"high": max(vals), "low": min(vals)}
        for day, vals in buckets.items()
        if len(vals) >= min_hours
    }


def parse_previous_runs(payload: Mapping[str, Any]) -> Dict[int, Daily]:
    """Previous-runs hourly payload -> {lead: daily extremes}; lead 0 is the latest run."""
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    out: Dict[int, Daily] = {}
    for lead in range(0, ARCHIVE_LEADS + 1):
        key = "temperature_2m" if lead == 0 else f"temperature_2m_previous_day{lead}"
        series = hourly.get(key)
        if series:
            out[lead] = aggregate_hourly(times, series)
    return out


def _hourly_variables() -> str:
    names = ["temperature_2m"] + [f"temperature_2m_previous_day{n}" for n in range(1, ARCHIVE_LEADS + 1)]
    return ",".join(names)


async def _get_json(client: Any, url: str, params: Mapping[str, Any], *, retries: int = 3) -> Dict[str, Any]:
    last: Optional[Exception] = None
    for attempt in range(retries):
        try:
            resp = await client.get(url, params=dict(params))
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:  # network hiccup or throttle: back off and retry
            last = exc
            await asyncio.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"{url} failed after {retries} tries: {last}")


async def fetch_observed(client: Any, station: Any, start: date, end: date) -> Daily:
    payload = await _get_json(client, ACIS_URL, {
        "sid": station.station_id, "sdate": start.isoformat(), "edate": end.isoformat(),
        "elems": "maxt,mint", "output": "json",
    })
    return parse_acis(payload)


async def fetch_forecast_archive(
    client: Any, station: Any, start: date, end: date, *, chunk_days: int = 180
) -> Dict[int, Daily]:
    """Forecasts as issued 0..6 days ahead for every day in [start, end]."""
    merged: Dict[int, Daily] = {}
    cursor = start
    while cursor <= end:
        stop = min(end, cursor + timedelta(days=chunk_days - 1))
        payload = await _get_json(client, PREVIOUS_RUNS_URL, {
            "latitude": station.latitude, "longitude": station.longitude,
            "hourly": _hourly_variables(), "temperature_unit": "fahrenheit",
            "timezone": station.timezone_name,
            "start_date": cursor.isoformat(), "end_date": stop.isoformat(),
        })
        for lead, daily in parse_previous_runs(payload).items():
            merged.setdefault(lead, {}).update(daily)
        cursor = stop + timedelta(days=1)
    return merged


# ------------------------------------------------------------------ features
def _value(daily: Optional[Daily], day: date, kind: str) -> Optional[float]:
    if not daily:
        return None
    return (daily.get(day.isoformat()) or {}).get(kind)


def _recent_bias(observed: Daily, day_ahead: Optional[Daily], issue_day: date, kind: str, window: int) -> float:
    """Mean (observed - day-ahead forecast) over the ``window`` days before ``issue_day``."""
    errors = []
    for back in range(1, window + 1):
        d = issue_day - timedelta(days=back)
        obs, fc = _value(observed, d, kind), _value(day_ahead, d, kind)
        if obs is not None and fc is not None:
            errors.append(obs - fc)
    return float(sum(errors) / len(errors)) if len(errors) >= max(2, window // 3) else float("nan")


def _last_observed(observed: Daily, issue_day: date, kind: str, *, max_back: int = 3) -> Optional[float]:
    for back in range(1, max_back + 1):
        value = _value(observed, issue_day - timedelta(days=back), kind)
        if value is not None:
            return value
    return None


def feature_vector(
    *,
    observed: Daily,
    forecasts: Mapping[int, Daily],
    target: date,
    kind: str,
    lead: int,
    station_index: int,
    forecast_lead_key: Optional[int] = None,
) -> Optional[List[float]]:
    """
    Features for one (station, target day, kind, lead).

    ``forecast_lead_key`` selects which archived run supplies the forecast and
    defaults to ``lead`` (what was predicted ``lead`` days ahead). Training and
    live scoring both use that default: for a day ``lead`` days from now the
    archive's ``previous_day{lead}`` series is today's run and
    ``previous_day{lead + 1}`` is yesterday's, so the ``revision`` feature means
    the same thing in both. (Reading key 0 live would compare today's run with
    itself, because the archive back-fills future days from the latest run.)
    """
    key = lead if forecast_lead_key is None else forecast_lead_key
    fc = _value(forecasts.get(key), target, kind)
    if fc is None:
        return None
    earlier = _value(forecasts.get(key + 1), target, kind)
    high = _value(forecasts.get(key), target, "high")
    low = _value(forecasts.get(key), target, "low")
    issue_day = target - timedelta(days=lead)
    last_obs = _last_observed(observed, issue_day, kind)
    doy = target.timetuple().tm_yday
    angle = 2.0 * math.pi * doy / 365.25
    nan = float("nan")
    return [
        float(fc),
        float(lead),
        float(fc - earlier) if earlier is not None else nan,
        float(high - low) if high is not None and low is not None else nan,
        math.sin(angle),
        math.cos(angle),
        _recent_bias(observed, forecasts.get(1), issue_day, kind, 7),
        _recent_bias(observed, forecasts.get(1), issue_day, kind, 30),
        float(fc - last_obs) if last_obs is not None else nan,
        float(station_index),
    ]


@dataclass
class StationHistory:
    station_key: str
    observed: Daily
    forecasts: Dict[int, Daily]


def build_rows(histories: Sequence[StationHistory], station_index: Mapping[str, int], kind: str) -> Tuple[np.ndarray, np.ndarray, List[str], List[str]]:
    """All training rows for ``kind``: (X, residual, target dates, station keys)."""
    xs: List[List[float]] = []
    ys: List[float] = []
    days: List[str] = []
    keys: List[str] = []
    for hist in histories:
        idx = station_index[hist.station_key]
        for iso_day, obs_row in hist.observed.items():
            obs = (obs_row or {}).get(kind)
            if obs is None:
                continue
            target = date.fromisoformat(iso_day)
            for lead in range(MIN_LEAD, MAX_LEAD + 1):
                feats = feature_vector(
                    observed=hist.observed, forecasts=hist.forecasts, target=target,
                    kind=kind, lead=lead, station_index=idx,
                )
                if feats is None:
                    continue
                xs.append(feats)
                ys.append(float(obs) - feats[0])
                days.append(iso_day)
                keys.append(hist.station_key)
    return np.asarray(xs, dtype=float).reshape(-1, len(FEATURE_NAMES)), np.asarray(ys, dtype=float), days, keys


# --------------------------------------------------------------------- model
def _new_regressor(loss: str = "squared_error", quantile: Optional[float] = None) -> Any:
    kwargs: Dict[str, Any] = dict(
        loss=loss, max_iter=250, learning_rate=0.05, max_depth=4, min_samples_leaf=40,
        l2_regularization=1.0, categorical_features=[FEATURE_NAMES.index("station_index")], random_state=7,
    )
    if quantile is not None:
        kwargs["quantile"] = quantile
    return HistGradientBoostingRegressor(**kwargs)


@dataclass
class KindModel:
    """Mean-error model plus the quantile pair that bounds it, for one kind."""

    mean: Any = None
    lower: Any = None
    upper: Any = None
    sigma_scale: float = 1.0
    validated: bool = False
    metrics: Dict[str, Any] = field(default_factory=dict)

    def fit(self, X: np.ndarray, y: np.ndarray) -> None:
        self.mean = _new_regressor().fit(X, y)
        self.lower = _new_regressor("quantile", 0.1587).fit(X, y)
        self.upper = _new_regressor("quantile", 0.8413).fit(X, y)

    def predict(self, X: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """Returns (mean error, sigma) per row."""
        shift = self.mean.predict(X)
        half_width = 0.5 * (self.upper.predict(X) - self.lower.predict(X))
        sigma = np.maximum(SIGMA_FLOOR_F, half_width * self.sigma_scale)
        return shift, sigma


def _split_indices(days: Sequence[str], fit_frac: float = 0.7, calib_frac: float = 0.15) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Chronological fit / sigma-calibration / holdout masks by target date."""
    unique = sorted(set(days))
    a = unique[int(len(unique) * fit_frac)]
    b = unique[int(len(unique) * (fit_frac + calib_frac))]
    arr = np.asarray(days)
    return arr < a, (arr >= a) & (arr < b), arr >= b


def _score(mu: np.ndarray, sigma: np.ndarray, obs: np.ndarray) -> Dict[str, float]:
    z = (obs - mu) / np.maximum(sigma, 1e-6)
    return {
        "mae": float(np.mean(np.abs(obs - mu))),
        "crps": float(np.mean(gaussian_crps(mu, sigma, obs))),
        "bin_log_loss": float(np.mean(bin_log_loss(mu, sigma, obs))),
        "coverage_1sigma": float(np.mean(np.abs(z) <= 1.0)),
    }


def train_kind(X: np.ndarray, y: np.ndarray, days: Sequence[str], keys: Sequence[str]) -> KindModel:
    """Fit, calibrate sigma, validate on the newest slice, then refit on everything."""
    model = KindModel()
    if not _SKLEARN_AVAILABLE or len(y) < MIN_TRAIN_ROWS:
        model.metrics = {"rows": int(len(y)), "reason": "not enough history" if _SKLEARN_AVAILABLE else "scikit-learn missing"}
        return model
    fit_mask, calib_mask, hold_mask = _split_indices(days)
    if fit_mask.sum() < MIN_TRAIN_ROWS // 2 or calib_mask.sum() < 30 or hold_mask.sum() < 30:
        model.metrics = {"rows": int(len(y)), "reason": "history too short to hold out a validation slice"}
        return model

    model.fit(X[fit_mask], y[fit_mask])
    shift_c, sigma_c = model.predict(X[calib_mask])
    z = (y[calib_mask] - shift_c) / sigma_c
    # Root-mean-square, not the centred std: a leftover bias on the calibration slice
    # must widen the spread instead of being subtracted out of it.
    model.sigma_scale = float(np.clip(np.sqrt(np.mean(z ** 2)), 0.6, 2.0))

    fc = X[hold_mask, 0]
    lead = X[hold_mask, 1]
    obs = fc + y[hold_mask]
    shift, sigma = model.predict(X[hold_mask])
    base_sigma = np.asarray([baseline_sigma(l) for l in lead])
    ml = _score(fc + shift, sigma, obs)
    base = _score(fc, base_sigma, obs)
    by_lead = {}
    for l in sorted(set(int(v) for v in lead)):
        m = lead == l
        by_lead[str(l)] = {
            "rows": int(m.sum()),
            "baseline": _score(fc[m], base_sigma[m], obs[m]),
            "model": _score(fc[m] + shift[m], sigma[m], obs[m]),
        }
    hold_keys = np.asarray(keys)[hold_mask]
    by_station = {}
    for key in sorted(set(hold_keys)):
        m = hold_keys == key
        by_station[key] = {
            "rows": int(m.sum()),
            "baseline_mae": float(np.mean(np.abs(obs[m] - fc[m]))),
            "model_mae": float(np.mean(np.abs(obs[m] - fc[m] - shift[m]))),
        }
    hold_days = sorted(set(np.asarray(days)[hold_mask]))
    model.validated = bool(ml["crps"] < base["crps"] and ml["bin_log_loss"] < base["bin_log_loss"])
    model.metrics = {
        "rows": int(len(y)), "holdout_rows": int(hold_mask.sum()),
        "holdout_from": hold_days[0], "holdout_to": hold_days[-1],
        "sigma_scale": round(model.sigma_scale, 3),
        "baseline": base, "model": ml, "by_lead": by_lead, "by_station": by_station,
        "crps_improvement_pct": round(100.0 * (1.0 - ml["crps"] / base["crps"]), 2) if base["crps"] > 0 else 0.0,
    }
    # Deploy a model that has seen all of history; keep the calibrated scale.
    scale = model.sigma_scale
    model.fit(X, y)
    model.sigma_scale = scale
    return model


@dataclass
class WeatherMLModel:
    kinds: Dict[str, KindModel] = field(default_factory=dict)
    station_index: Dict[str, int] = field(default_factory=dict)
    trained_ts: float = 0.0
    history_start: str = ""
    history_end: str = ""

    def is_usable(self, kind: str) -> bool:
        m = self.kinds.get(kind)
        return bool(m and m.validated and m.mean is not None)

    def predict(self, kind: str, features: Sequence[float]) -> Optional[Tuple[float, float]]:
        """(mu, sigma) for the settlement value, or None when not validated."""
        if not self.is_usable(kind):
            return None
        X = np.asarray([list(features)], dtype=float)
        shift, sigma = self.kinds[kind].predict(X)
        return float(features[0] + shift[0]), float(sigma[0])

    def report(self) -> Dict[str, Any]:
        return {
            "trained_at": datetime.fromtimestamp(self.trained_ts, tz=timezone.utc).isoformat() if self.trained_ts else None,
            "trained_ts": self.trained_ts,
            "history_start": self.history_start,
            "history_end": self.history_end,
            "stations": sorted(self.station_index),
            "features": list(FEATURE_NAMES),
            "leads": [MIN_LEAD, MAX_LEAD],
            "kinds": {k: {"validated": m.validated, **m.metrics} for k, m in self.kinds.items()},
        }

    def save(self, path: str = DEFAULT_MODEL_PATH, report_path: Optional[str] = DEFAULT_REPORT_PATH) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "wb") as fh:
            pickle.dump(self, fh)
        os.replace(tmp, path)
        if report_path:
            with open(report_path, "w", encoding="utf-8") as fh:
                json.dump(self.report(), fh, indent=2)

    @classmethod
    def load(cls, path: str = DEFAULT_MODEL_PATH) -> Optional["WeatherMLModel"]:
        """Load a model this program trained earlier (never a downloaded file)."""
        if not os.path.exists(path):
            return None
        try:
            with open(path, "rb") as fh:
                model = pickle.load(fh)
        except Exception:
            return None
        return model if isinstance(model, cls) else None


# ------------------------------------------------------------------ training
async def collect_history(
    stations: Mapping[str, Any], *, days: int = 700, end: Optional[date] = None, client: Any = None
) -> List[StationHistory]:
    """Download observed + as-issued forecast history for every station."""
    import httpx

    stop = end or (datetime.now(timezone.utc).date() - timedelta(days=2))
    start = stop - timedelta(days=days)
    own = client is None
    client = client or httpx.AsyncClient(timeout=60.0, headers={"User-Agent": "weather-ml-trainer"})
    histories: List[StationHistory] = []
    try:
        for key, station in stations.items():  # sequential: stay polite to free APIs
            try:
                observed = await fetch_observed(client, station, start, stop)
                forecasts = await fetch_forecast_archive(client, station, start, stop)
            except Exception:
                continue
            if observed and forecasts:
                histories.append(StationHistory(key, observed, forecasts))
    finally:
        if own:
            await client.aclose()
    return histories


def train_from_history(histories: Sequence[StationHistory]) -> WeatherMLModel:
    index = {h.station_key: i for i, h in enumerate(sorted(histories, key=lambda h: h.station_key))}
    model = WeatherMLModel(station_index=index, trained_ts=time.time())
    all_days = sorted(d for h in histories for d in h.observed)
    if all_days:
        model.history_start, model.history_end = all_days[0], all_days[-1]
    for kind in KINDS:
        X, y, days, keys = build_rows(histories, index, kind)
        model.kinds[kind] = train_kind(X, y, days, keys)
    return model


async def train_weather_model(
    *, days: int = 700, model_path: str = DEFAULT_MODEL_PATH, report_path: Optional[str] = DEFAULT_REPORT_PATH,
    stations: Optional[Mapping[str, Any]] = None,
) -> WeatherMLModel:
    """Download history, train, validate, save. Returns the trained model."""
    if stations is None:
        from src.data.weather_stations import KALSHI_WEATHER_STATIONS

        stations = KALSHI_WEATHER_STATIONS
    histories = await collect_history(stations, days=days)
    if not histories:
        raise RuntimeError("no weather history could be downloaded")
    # A dozen gradient-boosting fits: keep them off the event loop the bot trades on.
    model = await asyncio.to_thread(train_from_history, histories)
    model.save(model_path, report_path)
    reset_predictor_cache()
    return model


# ----------------------------------------------------------------- inference
class WeatherMLPredictor:
    """Live predictions: fetches the recent window per station, then scores."""

    def __init__(self, model: WeatherMLModel, *, client: Any = None, cache_seconds: float = 1800.0, max_age_days: float = 45.0):
        self.model = model
        self._client = client
        self._own_client = client is None
        self._cache: Dict[str, Tuple[float, Daily, Dict[int, Daily]]] = {}
        self._cache_seconds = cache_seconds
        self._failed: Dict[str, float] = {}
        self._retry_seconds = 300.0
        self.max_age_days = max_age_days

    @property
    def fresh(self) -> bool:
        return (time.time() - self.model.trained_ts) <= self.max_age_days * 86400.0

    def station_key(self, station: Any) -> Optional[str]:
        from src.data.weather_stations import KALSHI_WEATHER_STATIONS

        for key, info in KALSHI_WEATHER_STATIONS.items():
            if info.station_id == getattr(station, "station_id", None) and key in self.model.station_index:
                return key
        return None

    async def _recent(self, key: str, station: Any, today: date) -> Tuple[Daily, Dict[int, Daily]]:
        cached = self._cache.get(key)
        if cached and time.time() - cached[0] < self._cache_seconds:
            return cached[1], cached[2]
        if self._client is None:
            import httpx

            self._client = httpx.AsyncClient(timeout=15.0, headers={"User-Agent": "weather-ml"})
        start = today - timedelta(days=34)
        observed, forecasts = await asyncio.gather(
            fetch_observed(self._client, station, start, today),
            fetch_forecast_archive(self._client, station, start, today + timedelta(days=MAX_LEAD + 1)),
        )
        self._cache[key] = (time.time(), observed, forecasts)
        return observed, forecasts

    async def predict(self, station: Any, target: date, kind: str, lead_days: int, *, today: Optional[date] = None) -> Optional[Dict[str, Any]]:
        """Calibrated N(mu, sigma) for the station's daily ``kind``, or None."""
        if kind not in KINDS or not (MIN_LEAD <= int(lead_days) <= MAX_LEAD):
            return None
        if not self.fresh or not self.model.is_usable(kind):
            return None
        key = self.station_key(station)
        if key is None:
            return None
        issue_day = today or (target - timedelta(days=int(lead_days)))
        if time.time() - self._failed.get(key, 0.0) < self._retry_seconds:
            return None  # the data source just failed for this station; do not hammer it per market
        try:
            observed, forecasts = await self._recent(key, station, issue_day)
        except Exception:
            self._failed[key] = time.time()
            return None
        feats = feature_vector(
            observed=observed, forecasts=forecasts, target=target, kind=kind, lead=int(lead_days),
            station_index=self.model.station_index[key],
        )
        if feats is None:
            return None
        result = self.model.predict(kind, feats)
        if result is None:
            return None
        mu, sigma = result
        return {
            "mu": round(mu, 3), "sigma": round(sigma, 3), "forecast": round(feats[0], 3),
            "correction": round(mu - feats[0], 3), "lead_days": int(lead_days), "kind": kind,
            "features": {n: (None if math.isnan(v) else round(v, 4)) for n, v in zip(FEATURE_NAMES, feats)},
        }

    async def aclose(self) -> None:
        if self._own_client and self._client is not None:
            await self._client.aclose()
            self._client = None


_PREDICTOR: Optional[WeatherMLPredictor] = None
_PREDICTOR_MTIME: float = -1.0


def get_predictor(model_path: str = DEFAULT_MODEL_PATH) -> Optional[WeatherMLPredictor]:
    """Process-wide predictor, reloaded when the model file changes."""
    global _PREDICTOR, _PREDICTOR_MTIME
    try:
        mtime = os.path.getmtime(model_path)
    except OSError:
        return None
    if _PREDICTOR is None or mtime != _PREDICTOR_MTIME:
        model = WeatherMLModel.load(model_path)
        _PREDICTOR = WeatherMLPredictor(model) if model is not None else None
        _PREDICTOR_MTIME = mtime
    return _PREDICTOR


def reset_predictor_cache() -> None:
    global _PREDICTOR, _PREDICTOR_MTIME
    _PREDICTOR, _PREDICTOR_MTIME = None, -1.0


def model_age_days(model_path: str = DEFAULT_MODEL_PATH) -> Optional[float]:
    try:
        return (time.time() - os.path.getmtime(model_path)) / 86400.0
    except OSError:
        return None


async def ensure_fresh_model(*, max_age_days: float = 7.0, model_path: str = DEFAULT_MODEL_PATH) -> Optional[WeatherMLModel]:
    """Retrain when the saved model is missing or older than ``max_age_days``."""
    age = model_age_days(model_path)
    if age is not None and age <= max_age_days:
        return None
    return await train_weather_model(model_path=model_path)


def format_report(report: Mapping[str, Any]) -> str:
    lines = [
        f"Weather ML model - trained {report.get('trained_at') or 'never'}",
        f"  History {report.get('history_start')} to {report.get('history_end')}, stations: {', '.join(report.get('stations') or [])}",
    ]
    for kind, info in (report.get("kinds") or {}).items():
        if "model" not in info:
            lines.append(f"  {kind}: not trained ({info.get('reason', 'unknown')})")
            continue
        b, m = info["baseline"], info["model"]
        lines.append(
            f"  daily {kind}: {'IN USE' if info['validated'] else 'NOT USED (did not beat the baseline)'}"
            f" - {info['rows']} rows, tested on {info['holdout_rows']} unseen ({info['holdout_from']} to {info['holdout_to']})"
        )
        lines.append(f"      average miss     {b['mae']:.2f}F -> {m['mae']:.2f}F")
        lines.append(f"      CRPS             {b['crps']:.3f} -> {m['crps']:.3f}  ({info['crps_improvement_pct']:+.1f}%)")
        lines.append(f"      bin log loss     {b['bin_log_loss']:.3f} -> {m['bin_log_loss']:.3f}")
        lines.append(f"      1-sigma coverage {b['coverage_1sigma']:.0%} -> {m['coverage_1sigma']:.0%} (ideal 68%)")
        for lead, row in (info.get("by_lead") or {}).items():
            lines.append(f"      lead {lead}d: miss {row['baseline']['mae']:.2f}F -> {row['model']['mae']:.2f}F, CRPS {row['baseline']['crps']:.3f} -> {row['model']['crps']:.3f}")
    return "\n".join(lines)
