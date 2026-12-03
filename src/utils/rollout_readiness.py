"""Rollout-readiness reporting for the June 19 EV-gate upgrades."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import aiosqlite

from src.utils.calibration_metrics import expected_calibration_error, probability_buckets
from src.utils.probability_engine import (
    MIN_CALIBRATION_SAMPLES,
    calibration_shrink_slope,
)
from src.utils.rollout_cohort import extract_rollout_cohort, normalize_rollout_cohort


SEGMENT_ORDER = ("global", "0-6h", "6-24h", "1-3d", "3d+")
DEFAULT_RECENT_DAYS = 7
DEFAULT_CALIBRATION_LIMIT = 500
UNKNOWN_COHORT_ID = "legacy_or_unknown"


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_json(value: Any) -> Optional[Any]:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _parse_timestamp(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _latest_timestamp(values: Iterable[Any]) -> Optional[str]:
    latest: Optional[datetime] = None
    for value in values:
        parsed = _parse_timestamp(value)
        if parsed is None:
            continue
        if latest is None or parsed > latest:
            latest = parsed
    return latest.isoformat() if latest is not None else None


def _format_bool(value: Any) -> str:
    return "ON" if bool(value) else "off"


def _format_pct(value: Any) -> str:
    return f"{_safe_float(value) * 100.0:.1f}%"


def _format_optional_float(value: Any, digits: int = 3) -> str:
    if value is None:
        return "n/a"
    return f"{_safe_float(value):.{digits}f}"


def _unknown_rollout_cohort() -> Dict[str, Any]:
    return {"schema_version": 1, "id": UNKNOWN_COHORT_ID, "flags": {}}


def _cohort_from_payload(payload: Any, fallback: Any = None) -> Dict[str, Any]:
    cohort = extract_rollout_cohort(payload)
    if cohort is None and fallback is not None:
        cohort = normalize_rollout_cohort(fallback)
    return cohort or _unknown_rollout_cohort()


def _cohort_id(cohort: Mapping[str, Any]) -> str:
    return str(cohort.get("id") or UNKNOWN_COHORT_ID)


def _cohort_sort_key(row: Mapping[str, Any]) -> Tuple[int, str]:
    return (-_safe_int(row.get("sample_count") or row.get("total_orders")), str(row.get("id") or ""))


def _format_cohort_flags(cohort: Mapping[str, Any]) -> str:
    flags = cohort.get("flags")
    if not isinstance(flags, Mapping) or not flags:
        return str(cohort.get("id") or UNKNOWN_COHORT_ID)
    rendered = []
    for name in (
        "DECIDE_USE_CANONICAL_GATE",
        "CROSS_MARKET_POOL_ENABLED",
        "MAX_PORTFOLIO_USAGE_PCT",
        "MAX_EVENT_CONCENTRATION_PCT",
    ):
        value = flags.get(name)
        if isinstance(value, bool):
            rendered.append(f"{name}={_format_bool(value)}")
        elif name.endswith("_PCT"):
            rendered.append(f"{name}={_format_pct(value)}")
        else:
            rendered.append(f"{name}={value}")
    return ", ".join(rendered)


def _market_prior_row_sort_key(row: Mapping[str, Any]) -> Tuple[int, str]:
    segment = str(row.get("segment") or "")
    try:
        index = SEGMENT_ORDER.index(segment)
    except ValueError:
        index = len(SEGMENT_ORDER)
    return index, segment


def _trading_config(settings_obj: Any | None) -> Any:
    if settings_obj is not None:
        return getattr(settings_obj, "trading", settings_obj)
    from src.config.settings import settings

    return settings.trading


def _collect_flag_states(trading: Any) -> List[Dict[str, Any]]:
    portfolio_usage = _safe_float(
        getattr(trading, "max_portfolio_usage_pct", 1.0), 1.0
    )
    event_concentration = _safe_float(
        getattr(trading, "max_event_concentration_pct", 1.0), 1.0
    )
    return [
        {
            "name": "DECIDE_USE_CANONICAL_GATE",
            "value": bool(getattr(trading, "decide_use_canonical_gate", False)),
            "status": (
                "enabled"
                if bool(getattr(trading, "decide_use_canonical_gate", False))
                else "off"
            ),
            "detail": "decide.py main BUY path uses canonical EV gate"
            if bool(getattr(trading, "decide_use_canonical_gate", False))
            else "decide.py main BUY path still uses legacy gate",
        },
        {
            "name": "CROSS_MARKET_POOL_ENABLED",
            "value": bool(getattr(trading, "cross_market_pool_enabled", False)),
            "status": (
                "enabled"
                if bool(getattr(trading, "cross_market_pool_enabled", False))
                else "off"
            ),
            "detail": "Polymarket anchor can be pooled into live EV gate"
            if bool(getattr(trading, "cross_market_pool_enabled", False))
            else "cross-market anchor remains advisory only",
        },
        {
            "name": "MAX_PORTFOLIO_USAGE_PCT",
            "value": portfolio_usage,
            "status": "disabled" if portfolio_usage >= 1.0 else "enabled",
            "detail": (
                "dry-powder cap disabled"
                if portfolio_usage >= 1.0
                else f"blocks exposure above {_format_pct(portfolio_usage)}"
            ),
        },
        {
            "name": "MAX_EVENT_CONCENTRATION_PCT",
            "value": event_concentration,
            "status": "disabled" if event_concentration >= 1.0 else "enabled",
            "detail": (
                "event concentration cap disabled"
                if event_concentration >= 1.0
                else f"caps one event/series at {_format_pct(event_concentration)}"
            ),
        },
    ]


async def _market_prior_summary(db_manager: Any, trading: Any) -> Dict[str, Any]:
    enabled = bool(getattr(trading, "market_prior_calibration_enabled", True))
    rows = []
    for row in await db_manager.get_market_prior_models():
        model_brier = row.get("holdout_brier_model")
        identity_brier = row.get("holdout_brier_identity")
        brier_improvement = None
        if model_brier is not None and identity_brier is not None:
            brier_improvement = _safe_float(identity_brier) - _safe_float(model_brier)
        rows.append(
            {
                "segment": str(row.get("segment") or ""),
                "active": bool(row.get("active")),
                "model_form": str(row.get("model_form") or "platt"),
                "n_train": _safe_int(row.get("n_train")),
                "n_holdout": _safe_int(row.get("n_holdout")),
                "holdout_brier_model": row.get("holdout_brier_model"),
                "holdout_brier_identity": row.get("holdout_brier_identity"),
                "holdout_brier_improvement": brier_improvement,
                "fitted_at": row.get("fitted_at"),
            }
        )
    rows.sort(key=_market_prior_row_sort_key)
    active_rows = [row for row in rows if row["active"]]
    settled_outcomes = 0
    counter = getattr(db_manager, "count_settled_outcomes", None)
    if callable(counter):
        try:
            settled_outcomes = int(await counter())
        except Exception:
            settled_outcomes = 0

    if not enabled:
        status = "disabled"
        reason = "MARKET_PRIOR_CALIBRATION_ENABLED is off"
    elif active_rows:
        status = "active"
        reason = "active market-prior segments will replace raw mid when matched"
    else:
        status = "fail_closed"
        reason = "no active market_prior_models rows; EV gates fall back to raw mid"

    return {
        "enabled": enabled,
        "active": enabled and bool(active_rows),
        "fail_closed": enabled and not bool(active_rows),
        "status": status,
        "reason": reason,
        "active_segment_count": len(active_rows),
        "active_segments": [row["segment"] for row in active_rows],
        "latest_fitted_at": _latest_timestamp(row.get("fitted_at") for row in rows),
        "settled_outcomes": settled_outcomes,
        "segments": rows,
    }


def _summarize_calibration_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    trading: Any,
    recent_days: int,
    now: datetime,
    limit: int,
) -> Dict[str, Any]:
    cutoff = now - timedelta(days=max(1, int(recent_days)))
    bounded_rows = list(rows[: max(1, int(limit))])
    samples: List[Tuple[float, int]] = []
    recent_samples: List[Tuple[float, int]] = []
    recent_rows: List[Mapping[str, Any]] = []
    briers: List[float] = []
    recent_briers: List[float] = []
    predicted_sources: Dict[str, int] = {}
    market_types: Dict[str, int] = {}
    cohort_accumulators: Dict[str, Dict[str, Any]] = {}

    for row in bounded_rows:
        predicted = _safe_float(row.get("predicted_probability"))
        outcome = 1 if _safe_float(row.get("outcome")) >= 0.5 else 0
        if not (0.0 <= predicted <= 1.0):
            continue
        sample = (predicted, outcome)
        samples.append(sample)
        briers.append(_safe_float(row.get("brier_score"), (predicted - outcome) ** 2))

        payload = _safe_json(row.get("payload_json")) or {}
        predicted_source = (
            str(payload.get("predicted_source") or row.get("source") or "unknown")
            if isinstance(payload, dict)
            else str(row.get("source") or "unknown")
        )
        predicted_sources[predicted_source] = predicted_sources.get(predicted_source, 0) + 1

        market_type = str(row.get("market_type") or "unknown")
        market_types[market_type] = market_types.get(market_type, 0) + 1

        settled_at = _parse_timestamp(row.get("settled_at"))
        is_recent = settled_at is not None and settled_at >= cutoff
        if is_recent:
            recent_samples.append(sample)
            recent_briers.append(briers[-1])
            recent_rows.append(row)

        cohort = _cohort_from_payload(payload)
        cohort_id = _cohort_id(cohort)
        acc = cohort_accumulators.setdefault(
            cohort_id,
            {
                "cohort": cohort,
                "samples": [],
                "recent_samples": [],
                "briers": [],
                "recent_briers": [],
                "predicted_source_counts": {},
                "market_type_counts": {},
            },
        )
        acc["samples"].append(sample)
        acc["briers"].append(briers[-1])
        if is_recent:
            acc["recent_samples"].append(sample)
            acc["recent_briers"].append(briers[-1])
        acc["predicted_source_counts"][predicted_source] = (
            acc["predicted_source_counts"].get(predicted_source, 0) + 1
        )
        acc["market_type_counts"][market_type] = (
            acc["market_type_counts"].get(market_type, 0) + 1
        )

    enabled = bool(getattr(trading, "calibration_shrink_enabled", True))
    slope = calibration_shrink_slope(samples)
    recent_slope = calibration_shrink_slope(recent_samples)

    if not enabled:
        status = "disabled"
        reason = "CALIBRATION_SHRINK_ENABLED is off"
    elif len(samples) < MIN_CALIBRATION_SAMPLES:
        status = "neutral_not_enough_samples"
        reason = (
            f"only {len(samples)} calibration samples; live gate keeps shrink slope at 1.0"
        )
    else:
        status = "active"
        reason = "settlement calibration has enough samples for shrink estimation"

    buckets = probability_buckets(samples)
    populated_buckets = [bucket for bucket in buckets if bucket.count > 0]
    cohorts: List[Dict[str, Any]] = []
    for cohort_id, acc in cohort_accumulators.items():
        cohort_samples = acc["samples"]
        cohort_recent_samples = acc["recent_samples"]
        cohort_briers = acc["briers"]
        cohort_recent_briers = acc["recent_briers"]
        if not enabled:
            cohort_status = "disabled"
            cohort_reason = "CALIBRATION_SHRINK_ENABLED is off"
        elif len(cohort_samples) < MIN_CALIBRATION_SAMPLES:
            cohort_status = "neutral_not_enough_samples"
            cohort_reason = (
                f"only {len(cohort_samples)} cohort samples; need "
                f"{MIN_CALIBRATION_SAMPLES}"
            )
        else:
            cohort_status = "active"
            cohort_reason = "cohort has enough samples for shrink estimation"
        cohorts.append(
            {
                "id": cohort_id,
                "cohort": acc["cohort"],
                "status": cohort_status,
                "reason": cohort_reason,
                "sample_count": len(cohort_samples),
                "recent_sample_count": len(cohort_recent_samples),
                "shrink_slope": calibration_shrink_slope(cohort_samples),
                "recent_shrink_slope": calibration_shrink_slope(cohort_recent_samples),
                "ece": expected_calibration_error(cohort_samples),
                "recent_ece": expected_calibration_error(cohort_recent_samples),
                "average_brier_score": (
                    sum(cohort_briers) / len(cohort_briers) if cohort_briers else None
                ),
                "recent_average_brier_score": (
                    sum(cohort_recent_briers) / len(cohort_recent_briers)
                    if cohort_recent_briers
                    else None
                ),
                "predicted_source_counts": dict(
                    sorted(
                        acc["predicted_source_counts"].items(),
                        key=lambda item: (-item[1], item[0]),
                    )
                ),
                "market_type_counts": dict(
                    sorted(
                        acc["market_type_counts"].items(),
                        key=lambda item: (-item[1], item[0]),
                    )[:8]
                ),
            }
        )
    cohorts.sort(key=_cohort_sort_key)
    return {
        "enabled": enabled,
        "status": status,
        "reason": reason,
        "sample_count": len(samples),
        "recent_sample_count": len(recent_samples),
        "window_days": max(1, int(recent_days)),
        "limit": max(1, int(limit)),
        "min_samples_for_shrink": MIN_CALIBRATION_SAMPLES,
        "latest_settled_at": _latest_timestamp(row.get("settled_at") for row in rows),
        "shrink_slope": slope,
        "recent_shrink_slope": recent_slope,
        "ece": expected_calibration_error(samples),
        "recent_ece": expected_calibration_error(recent_samples),
        "average_brier_score": sum(briers) / len(briers) if briers else None,
        "recent_average_brier_score": (
            sum(recent_briers) / len(recent_briers) if recent_briers else None
        ),
        "populated_bucket_count": len(populated_buckets),
        "bucket_count": len(buckets),
        "predicted_source_counts": dict(
            sorted(predicted_sources.items(), key=lambda item: (-item[1], item[0]))
        ),
        "market_type_counts": dict(
            sorted(market_types.items(), key=lambda item: (-item[1], item[0]))[:8]
        ),
        "cohorts": cohorts,
        "recent_examples": [
            {
                "settled_at": row.get("settled_at"),
                "market_id": row.get("market_id"),
                "predicted_probability": row.get("predicted_probability"),
                "outcome": row.get("outcome"),
                "brier_score": row.get("brier_score"),
                "market_type": row.get("market_type"),
            }
            for row in recent_rows[:5]
        ],
    }


async def _load_calibration_summary(
    db_path: str,
    *,
    trading: Any,
    recent_days: int,
    now: datetime,
    limit: int,
) -> Dict[str, Any]:
    rows: List[Mapping[str, Any]] = []
    try:
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                SELECT id, market_id, strategy, category, market_type,
                       predicted_probability, outcome, brier_score,
                       realized_ev, pnl, source, settled_at, payload_json
                FROM settlement_calibration
                WHERE predicted_probability IS NOT NULL
                  AND outcome IS NOT NULL
                ORDER BY datetime(settled_at) DESC, id DESC
                LIMIT ?
                """,
                (max(int(limit), MIN_CALIBRATION_SAMPLES),),
            )
            rows = [dict(row) for row in await cursor.fetchall()]
    except aiosqlite.Error:
        rows = []
    return _summarize_calibration_rows(
        rows,
        trading=trading,
        recent_days=recent_days,
        now=now,
        limit=limit,
    )


async def _load_current_shadow_halt(
    db_path: str,
    *,
    strategy: str,
    now: datetime,
) -> Optional[Dict[str, Any]]:
    try:
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                SELECT strategy, halt_date, reason, loss_amount, budget, halted_at
                FROM strategy_halts
                WHERE strategy = ?
                  AND halt_date = ?
                  AND reason LIKE 'shadow_drift_%'
                LIMIT 1
                """,
                (strategy, now.date().isoformat()),
            )
            row = await cursor.fetchone()
            return dict(row) if row else None
    except aiosqlite.Error:
        return None


async def _load_shadow_drift_summary(
    db_path: str,
    *,
    trading: Any,
    strategy: str,
    recent_days: int,
    now: datetime,
) -> Dict[str, Any]:
    cutoff = now - timedelta(days=max(1, int(recent_days)))
    rows: List[Mapping[str, Any]] = []
    try:
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            if strategy == "all":
                cursor = await db.execute(
                    """
                    SELECT s.*, p.entry_price AS position_entry_price,
                           COALESCE(NULLIF(p.quantity, 0), s.quantity) AS position_quantity
                    FROM shadow_orders s
                    LEFT JOIN positions p ON p.id = s.position_id
                    ORDER BY datetime(s.placed_at) DESC, s.id DESC
                    """
                )
            else:
                cursor = await db.execute(
                    """
                    SELECT s.*, p.entry_price AS position_entry_price,
                           COALESCE(NULLIF(p.quantity, 0), s.quantity) AS position_quantity
                    FROM shadow_orders s
                    LEFT JOIN positions p ON p.id = s.position_id
                    WHERE s.strategy = ?
                    ORDER BY datetime(s.placed_at) DESC, s.id DESC
                    """,
                    (strategy,),
                )
            rows = [dict(row) for row in await cursor.fetchall()]
    except aiosqlite.Error:
        rows = []

    recent_rows = [
        row
        for row in rows
        if (parsed := _parse_timestamp(row.get("placed_at"))) is not None
        and parsed >= cutoff
    ]
    entry_price_deltas: List[float] = []
    entry_cost_deltas: List[float] = []
    shadow_rejected_entries = 0

    for row in recent_rows:
        if str(row.get("action") or "").lower() != "buy":
            continue
        if row.get("position_id") is None or row.get("position_entry_price") is None:
            continue
        if str(row.get("status") or "").lower() != "filled":
            shadow_rejected_entries += 1
            continue
        shadow_price = _safe_float(row.get("filled_price"), _safe_float(row.get("price")))
        position_price = _safe_float(row.get("position_entry_price"))
        quantity = _safe_float(row.get("position_quantity"), _safe_float(row.get("quantity")))
        delta = position_price - shadow_price
        entry_price_deltas.append(delta)
        entry_cost_deltas.append(delta * quantity)

    total_orders = len(recent_rows)
    filled_orders = sum(1 for row in recent_rows if str(row.get("status")).lower() == "filled")
    rejected_orders = sum(
        1 for row in recent_rows if str(row.get("status")).lower() == "rejected"
    )
    resting_orders = sum(
        1 for row in recent_rows if str(row.get("status")).lower() == "resting"
    )
    entry_orders = sum(1 for row in recent_rows if str(row.get("action")).lower() == "buy")
    exit_orders = sum(1 for row in recent_rows if str(row.get("action")).lower() == "sell")
    avg_delta = (
        sum(entry_price_deltas) / len(entry_price_deltas) if entry_price_deltas else 0.0
    )
    avg_abs_delta = (
        sum(abs(delta) for delta in entry_price_deltas) / len(entry_price_deltas)
        if entry_price_deltas
        else 0.0
    )
    max_abs_delta = max((abs(delta) for delta in entry_price_deltas), default=0.0)
    total_cost_delta = sum(entry_cost_deltas)

    min_matched = _safe_int(getattr(trading, "shadow_drift_min_matched_entries", 5), 5)
    avg_abs_threshold_cents = _safe_float(
        getattr(trading, "shadow_drift_max_avg_abs_entry_delta_cents", 2.0), 2.0
    )
    cost_threshold = _safe_float(
        getattr(trading, "shadow_drift_max_total_entry_cost_delta_usd", 25.0), 25.0
    )
    avg_abs_cents = avg_abs_delta * 100.0
    cost_abs = abs(total_cost_delta)
    breaches = []
    if len(entry_price_deltas) >= min_matched and avg_abs_cents > avg_abs_threshold_cents:
        breaches.append("avg_abs_entry_delta")
    if len(entry_price_deltas) >= min_matched and cost_abs > cost_threshold:
        breaches.append("total_entry_cost_delta")

    enabled = bool(getattr(trading, "shadow_drift_auto_pause_enabled", False))
    if not enabled:
        status = "disabled"
        reason = "SHADOW_DRIFT_AUTO_PAUSE_ENABLED is off"
    elif total_orders <= 0:
        status = "no_recent_shadow_orders"
        reason = "no shadow orders in the selected window"
    elif len(entry_price_deltas) < min_matched:
        status = "insufficient_matched_entries"
        reason = (
            f"{len(entry_price_deltas)} matched entries; need {min_matched} before halting"
        )
    elif breaches:
        status = "breach"
        reason = ", ".join(breaches)
    else:
        status = "within_threshold"
        reason = "matched shadow entries are within configured drift thresholds"

    current_halt = await _load_current_shadow_halt(db_path, strategy=strategy, now=now)
    cohort_groups: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        payload = _safe_json(row.get("payload_json")) or {}
        cohort = _cohort_from_payload(payload, row.get("rollout_cohort"))
        cohort_id = _cohort_id(cohort)
        group = cohort_groups.setdefault(
            cohort_id,
            {"cohort": cohort, "rows": [], "recent_rows": []},
        )
        group["rows"].append(row)
        placed_at = _parse_timestamp(row.get("placed_at"))
        if placed_at is not None and placed_at >= cutoff:
            group["recent_rows"].append(row)

    def _summarize_shadow_cohort(
        cohort_id: str,
        cohort: Mapping[str, Any],
        cohort_rows: Sequence[Mapping[str, Any]],
        cohort_recent_rows: Sequence[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        cohort_entry_price_deltas: List[float] = []
        cohort_entry_cost_deltas: List[float] = []
        cohort_shadow_rejected_entries = 0
        for row in cohort_recent_rows:
            if str(row.get("action") or "").lower() != "buy":
                continue
            if row.get("position_id") is None or row.get("position_entry_price") is None:
                continue
            if str(row.get("status") or "").lower() != "filled":
                cohort_shadow_rejected_entries += 1
                continue
            shadow_price = _safe_float(
                row.get("filled_price"), _safe_float(row.get("price"))
            )
            position_price = _safe_float(row.get("position_entry_price"))
            quantity = _safe_float(
                row.get("position_quantity"), _safe_float(row.get("quantity"))
            )
            delta = position_price - shadow_price
            cohort_entry_price_deltas.append(delta)
            cohort_entry_cost_deltas.append(delta * quantity)

        cohort_total_orders = len(cohort_recent_rows)
        cohort_entry_orders = sum(
            1 for row in cohort_recent_rows if str(row.get("action")).lower() == "buy"
        )
        cohort_exit_orders = sum(
            1 for row in cohort_recent_rows if str(row.get("action")).lower() == "sell"
        )
        cohort_filled_orders = sum(
            1 for row in cohort_recent_rows if str(row.get("status")).lower() == "filled"
        )
        cohort_rejected_orders = sum(
            1 for row in cohort_recent_rows if str(row.get("status")).lower() == "rejected"
        )
        cohort_resting_orders = sum(
            1 for row in cohort_recent_rows if str(row.get("status")).lower() == "resting"
        )
        cohort_avg_delta = (
            sum(cohort_entry_price_deltas) / len(cohort_entry_price_deltas)
            if cohort_entry_price_deltas
            else 0.0
        )
        cohort_avg_abs_delta = (
            sum(abs(delta) for delta in cohort_entry_price_deltas)
            / len(cohort_entry_price_deltas)
            if cohort_entry_price_deltas
            else 0.0
        )
        cohort_max_abs_delta = max(
            (abs(delta) for delta in cohort_entry_price_deltas), default=0.0
        )
        cohort_total_cost_delta = sum(cohort_entry_cost_deltas)
        cohort_avg_abs_cents = cohort_avg_abs_delta * 100.0
        cohort_cost_abs = abs(cohort_total_cost_delta)
        cohort_breaches = []
        if (
            len(cohort_entry_price_deltas) >= min_matched
            and cohort_avg_abs_cents > avg_abs_threshold_cents
        ):
            cohort_breaches.append("avg_abs_entry_delta")
        if (
            len(cohort_entry_price_deltas) >= min_matched
            and cohort_cost_abs > cost_threshold
        ):
            cohort_breaches.append("total_entry_cost_delta")
        if not enabled:
            cohort_status = "disabled"
            cohort_reason = "SHADOW_DRIFT_AUTO_PAUSE_ENABLED is off"
        elif cohort_total_orders <= 0:
            cohort_status = "no_recent_shadow_orders"
            cohort_reason = "no shadow orders in the selected window"
        elif len(cohort_entry_price_deltas) < min_matched:
            cohort_status = "insufficient_matched_entries"
            cohort_reason = (
                f"{len(cohort_entry_price_deltas)} matched entries; need {min_matched}"
            )
        elif cohort_breaches:
            cohort_status = "breach"
            cohort_reason = ", ".join(cohort_breaches)
        else:
            cohort_status = "within_threshold"
            cohort_reason = "cohort shadow entries are within configured drift thresholds"
        return {
            "id": cohort_id,
            "cohort": dict(cohort),
            "status": cohort_status,
            "reason": cohort_reason,
            "total_orders": cohort_total_orders,
            "entry_orders": cohort_entry_orders,
            "exit_orders": cohort_exit_orders,
            "filled_orders": cohort_filled_orders,
            "resting_orders": cohort_resting_orders,
            "rejected_orders": cohort_rejected_orders,
            "matched_position_entries": len(cohort_entry_price_deltas),
            "shadow_rejected_entries": cohort_shadow_rejected_entries,
            "avg_entry_price_delta": cohort_avg_delta,
            "avg_abs_entry_price_delta": cohort_avg_abs_delta,
            "avg_abs_entry_price_delta_cents": cohort_avg_abs_cents,
            "max_abs_entry_price_delta": cohort_max_abs_delta,
            "max_abs_entry_price_delta_cents": cohort_max_abs_delta * 100.0,
            "total_entry_cost_delta": cohort_total_cost_delta,
            "breaches": cohort_breaches,
            "latest_order_at": _latest_timestamp(
                row.get("placed_at") for row in cohort_rows
            ),
        }

    cohorts = [
        _summarize_shadow_cohort(
            cohort_id,
            group["cohort"],
            group["rows"],
            group["recent_rows"],
        )
        for cohort_id, group in cohort_groups.items()
    ]
    cohorts.sort(key=_cohort_sort_key)
    return {
        "enabled": enabled,
        "status": status,
        "reason": reason,
        "strategy": strategy,
        "window_days": max(1, int(recent_days)),
        "thresholds": {
            "min_matched_entries": min_matched,
            "max_avg_abs_entry_delta_cents": avg_abs_threshold_cents,
            "max_total_entry_cost_delta_usd": cost_threshold,
        },
        "total_orders": total_orders,
        "entry_orders": entry_orders,
        "exit_orders": exit_orders,
        "filled_orders": filled_orders,
        "resting_orders": resting_orders,
        "rejected_orders": rejected_orders,
        "matched_position_entries": len(entry_price_deltas),
        "shadow_rejected_entries": shadow_rejected_entries,
        "avg_entry_price_delta": avg_delta,
        "avg_abs_entry_price_delta": avg_abs_delta,
        "avg_abs_entry_price_delta_cents": avg_abs_cents,
        "max_abs_entry_price_delta": max_abs_delta,
        "max_abs_entry_price_delta_cents": max_abs_delta * 100.0,
        "total_entry_cost_delta": total_cost_delta,
        "breaches": breaches,
        "latest_order_at": _latest_timestamp(row.get("placed_at") for row in rows),
        "current_halt": current_halt,
        "cohorts": cohorts,
    }


def _build_cohort_rollup(
    calibration: Mapping[str, Any],
    shadow_drift: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    cohorts: Dict[str, Dict[str, Any]] = {}
    for row in calibration.get("cohorts") or []:
        cohort_id = str(row.get("id") or UNKNOWN_COHORT_ID)
        entry = cohorts.setdefault(
            cohort_id,
            {"id": cohort_id, "cohort": row.get("cohort") or _unknown_rollout_cohort()},
        )
        entry["calibration"] = row
    for row in shadow_drift.get("cohorts") or []:
        cohort_id = str(row.get("id") or UNKNOWN_COHORT_ID)
        entry = cohorts.setdefault(
            cohort_id,
            {"id": cohort_id, "cohort": row.get("cohort") or _unknown_rollout_cohort()},
        )
        if not entry.get("cohort") or _cohort_id(entry["cohort"]) == UNKNOWN_COHORT_ID:
            entry["cohort"] = row.get("cohort") or entry["cohort"]
        entry["shadow_drift"] = row

    min_calibration_samples = MIN_CALIBRATION_SAMPLES
    thresholds = shadow_drift.get("thresholds") or {}
    min_shadow_entries = _safe_int(thresholds.get("min_matched_entries"), 5)
    rollup: List[Dict[str, Any]] = []
    for cohort_id, entry in cohorts.items():
        calibration_row = entry.get("calibration") or {}
        shadow_row = entry.get("shadow_drift") or {}
        calibration_samples = _safe_int(calibration_row.get("sample_count"), 0)
        matched_shadow_entries = _safe_int(
            shadow_row.get("matched_position_entries"), 0
        )
        shadow_breaches = list(shadow_row.get("breaches") or [])
        blockers = []
        if calibration_samples < min_calibration_samples:
            blockers.append("needs_calibration_samples")
        if matched_shadow_entries < min_shadow_entries:
            blockers.append("needs_shadow_samples")
        if shadow_breaches:
            blockers.extend(f"drift_{breach}" for breach in shadow_breaches)
        readiness_status = "candidate_safe" if not blockers else blockers[0]
        rollup.append(
            {
                "id": cohort_id,
                "cohort": entry.get("cohort") or _unknown_rollout_cohort(),
                "readiness_status": readiness_status,
                "safe_to_enable_next": readiness_status == "candidate_safe",
                "blockers": blockers,
                "calibration_status": calibration_row.get("status"),
                "calibration_sample_count": calibration_samples,
                "calibration_recent_sample_count": _safe_int(
                    calibration_row.get("recent_sample_count"), 0
                ),
                "calibration_ece": calibration_row.get("ece"),
                "calibration_recent_ece": calibration_row.get("recent_ece"),
                "shadow_status": shadow_row.get("status"),
                "shadow_matched_position_entries": matched_shadow_entries,
                "shadow_avg_abs_entry_price_delta_cents": shadow_row.get(
                    "avg_abs_entry_price_delta_cents"
                ),
                "shadow_total_entry_cost_delta": shadow_row.get(
                    "total_entry_cost_delta"
                ),
            }
        )
    rollup.sort(
        key=lambda row: (
            0 if row.get("safe_to_enable_next") else 1,
            -_safe_int(row.get("calibration_sample_count"), 0),
            str(row.get("id") or ""),
        )
    )
    return rollup


async def build_rollout_readiness_report(
    db_manager: Any,
    *,
    settings_obj: Any | None = None,
    strategy: str = "live_trade",
    recent_days: int = DEFAULT_RECENT_DAYS,
    calibration_limit: int = DEFAULT_CALIBRATION_LIMIT,
    refresh_calibration: bool = False,
    now: datetime | None = None,
) -> Dict[str, Any]:
    """Build a JSON-serializable rollout-readiness report."""

    trading = _trading_config(settings_obj)
    now_utc = now or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    now_utc = now_utc.astimezone(timezone.utc)

    refreshed_rows: Optional[int] = None
    if refresh_calibration:
        refresher = getattr(db_manager, "refresh_settlement_calibration", None)
        if callable(refresher):
            refreshed_rows = int(await refresher())

    market_prior = await _market_prior_summary(db_manager, trading)
    calibration = await _load_calibration_summary(
        str(getattr(db_manager, "db_path", "")),
        trading=trading,
        recent_days=recent_days,
        now=now_utc,
        limit=calibration_limit,
    )
    shadow_drift = await _load_shadow_drift_summary(
        str(getattr(db_manager, "db_path", "")),
        trading=trading,
        strategy=strategy,
        recent_days=recent_days,
        now=now_utc,
    )

    return {
        "generated_at": now_utc.isoformat(),
        "db_path": str(getattr(db_manager, "db_path", "")),
        "strategy": strategy,
        "window_days": max(1, int(recent_days)),
        "refreshed_calibration_rows": refreshed_rows,
        "flags": _collect_flag_states(trading),
        "market_prior": market_prior,
        "calibration": calibration,
        "shadow_drift": shadow_drift,
        "cohort_rollup": _build_cohort_rollup(calibration, shadow_drift),
    }


def render_rollout_readiness_report(report: Mapping[str, Any]) -> str:
    """Render the rollout-readiness report as compact terminal text."""

    lines: List[str] = []
    lines.append("=" * 88)
    lines.append("  JUNE 19 EV-GATE ROLLOUT READINESS")
    lines.append("=" * 88)
    lines.append(
        "  "
        f"Window: last {report.get('window_days')} days | "
        f"Strategy: {report.get('strategy')} | DB: {report.get('db_path')}"
    )
    refreshed = report.get("refreshed_calibration_rows")
    if refreshed is not None:
        lines.append(f"  Calibration rows refreshed first: {refreshed}")

    lines.append("")
    lines.append("  Flags")
    for flag in report.get("flags", []):
        value = flag.get("value")
        if isinstance(value, bool):
            display_value = _format_bool(value)
        elif str(flag.get("name", "")).endswith("_PCT"):
            display_value = _format_pct(value)
        else:
            display_value = str(value)
        lines.append(
            f"    {str(flag.get('name')):<34} {display_value:>8}  "
            f"{flag.get('detail')}"
        )

    market_prior = report.get("market_prior", {}) or {}
    lines.append("")
    lines.append(
        "  Market-Prior Calibration: "
        f"{str(market_prior.get('status', 'unknown')).upper()} - "
        f"{market_prior.get('reason', '')}"
    )
    lines.append(
        "    "
        f"enabled={_format_bool(market_prior.get('enabled'))} | "
        f"active_segments={market_prior.get('active_segment_count', 0)} "
        f"({', '.join(market_prior.get('active_segments') or []) or 'none'}) | "
        f"latest_fit={market_prior.get('latest_fitted_at') or 'n/a'} | "
        f"settled_outcomes={market_prior.get('settled_outcomes', 0)}"
    )
    segments = market_prior.get("segments") or []
    if segments:
        lines.append("    Segment       Form       N train  N hold  Holdout edge  Active")
        for row in segments:
            lines.append(
                "    "
                f"{str(row.get('segment')):<12}"
                f"{str(row.get('model_form') or 'platt'):<10}"
                f"{_safe_int(row.get('n_train')):>8}"
                f"{_safe_int(row.get('n_holdout')):>8}"
                f"{_format_optional_float(row.get('holdout_brier_improvement'), 5):>14}"
                f"{_format_bool(row.get('active')):>8}"
            )

    calibration = report.get("calibration", {}) or {}
    lines.append("")
    lines.append(
        "  Settlement Calibration Evidence: "
        f"{str(calibration.get('status', 'unknown')).upper()} - "
        f"{calibration.get('reason', '')}"
    )
    lines.append(
        "    "
        f"samples(last {calibration.get('limit')})={calibration.get('sample_count', 0)} | "
        f"recent={calibration.get('recent_sample_count', 0)} | "
        f"slope={_format_optional_float(calibration.get('shrink_slope'), 3)} | "
        f"recent_slope={_format_optional_float(calibration.get('recent_shrink_slope'), 3)} | "
        f"ECE={_format_optional_float(calibration.get('ece'), 3)} | "
        f"recent_ECE={_format_optional_float(calibration.get('recent_ece'), 3)}"
    )
    lines.append(
        "    "
        f"avg_brier={_format_optional_float(calibration.get('average_brier_score'), 3)} | "
        f"recent_avg_brier="
        f"{_format_optional_float(calibration.get('recent_average_brier_score'), 3)} | "
        f"buckets={calibration.get('populated_bucket_count', 0)}/"
        f"{calibration.get('bucket_count', 0)} | "
        f"latest_settled={calibration.get('latest_settled_at') or 'n/a'}"
    )
    source_counts = calibration.get("predicted_source_counts") or {}
    if source_counts:
        rendered_sources = ", ".join(
            f"{name}={count}" for name, count in list(source_counts.items())[:5]
        )
        lines.append(f"    sources: {rendered_sources}")
    market_type_counts = calibration.get("market_type_counts") or {}
    if market_type_counts:
        rendered_types = ", ".join(
            f"{name}={count}" for name, count in list(market_type_counts.items())[:5]
        )
        lines.append(f"    market types: {rendered_types}")
    calibration_cohorts = calibration.get("cohorts") or []
    if calibration_cohorts:
        lines.append("    Cohorts:")
        for row in calibration_cohorts[:8]:
            lines.append(
                "      "
                f"{str(row.get('status', 'unknown')):<26} "
                f"samples={row.get('sample_count', 0):>4} "
                f"recent={row.get('recent_sample_count', 0):>4} "
                f"slope={_format_optional_float(row.get('shrink_slope'), 3)} "
                f"ECE={_format_optional_float(row.get('ece'), 3)} | "
                f"{_format_cohort_flags(row.get('cohort') or {})}"
            )

    shadow = report.get("shadow_drift", {}) or {}
    thresholds = shadow.get("thresholds", {}) or {}
    lines.append("")
    lines.append(
        "  Shadow Drift Evidence: "
        f"{str(shadow.get('status', 'unknown')).upper()} - {shadow.get('reason', '')}"
    )
    lines.append(
        "    "
        f"auto_pause={_format_bool(shadow.get('enabled'))} | "
        f"orders={shadow.get('total_orders', 0)} "
        f"(entry={shadow.get('entry_orders', 0)}, exit={shadow.get('exit_orders', 0)}, "
        f"filled={shadow.get('filled_orders', 0)}, rejected={shadow.get('rejected_orders', 0)}) | "
        f"matched={shadow.get('matched_position_entries', 0)}/"
        f"{thresholds.get('min_matched_entries', 0)}"
    )
    lines.append(
        "    "
        f"avg_abs_entry_delta={_format_optional_float(shadow.get('avg_abs_entry_price_delta_cents'), 2)}c "
        f"(max {_safe_float(thresholds.get('max_avg_abs_entry_delta_cents'), 0.0):.2f}c) | "
        f"cost_drift=${_format_optional_float(shadow.get('total_entry_cost_delta'), 2)} "
        f"(max ${_safe_float(thresholds.get('max_total_entry_cost_delta_usd'), 0.0):.2f}) | "
        f"latest_order={shadow.get('latest_order_at') or 'n/a'}"
    )
    current_halt = shadow.get("current_halt")
    if current_halt:
        lines.append(
            "    "
            f"current shadow-drift halt: {current_halt.get('reason')} "
            f"at {current_halt.get('halted_at')}"
        )
    shadow_cohorts = shadow.get("cohorts") or []
    if shadow_cohorts:
        lines.append("    Cohorts:")
        for row in shadow_cohorts[:8]:
            lines.append(
                "      "
                f"{str(row.get('status', 'unknown')):<26} "
                f"orders={row.get('total_orders', 0):>4} "
                f"matched={row.get('matched_position_entries', 0):>4} "
                f"avg_abs={_format_optional_float(row.get('avg_abs_entry_price_delta_cents'), 2)}c "
                f"cost=${_format_optional_float(row.get('total_entry_cost_delta'), 2)} | "
                f"{_format_cohort_flags(row.get('cohort') or {})}"
            )

    rollup = report.get("cohort_rollup") or []
    if rollup:
        lines.append("")
        lines.append("  Cohort Rollup")
        for row in rollup[:8]:
            safe_label = "SAFE" if row.get("safe_to_enable_next") else "hold"
            blockers = ", ".join(row.get("blockers") or []) or "none"
            lines.append(
                "    "
                f"{safe_label:<4} {str(row.get('readiness_status', 'unknown')):<28} "
                f"cal={row.get('calibration_sample_count', 0):>4} "
                f"shadow={row.get('shadow_matched_position_entries', 0):>4} "
                f"blockers={blockers} | "
                f"{_format_cohort_flags(row.get('cohort') or {})}"
            )

    lines.append("=" * 88)
    return "\n".join(lines)
