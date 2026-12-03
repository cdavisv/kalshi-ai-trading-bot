"""Stable rollout-cohort metadata for live-trade telemetry."""

from __future__ import annotations

import json
from typing import Any, Dict, Mapping, Optional


ROLLOUT_COHORT_SCHEMA_VERSION = 1
ROLLOUT_FLAG_NAMES = (
    "DECIDE_USE_CANONICAL_GATE",
    "CROSS_MARKET_POOL_ENABLED",
    "MAX_PORTFOLIO_USAGE_PCT",
    "MAX_EVENT_CONCENTRATION_PCT",
)


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _format_bool(value: Any) -> str:
    return "on" if bool(value) else "off"


def _format_ratio(value: Any) -> str:
    return f"{_safe_float(value, 1.0):.4f}"


def _cohort_id(flags: Mapping[str, Any]) -> str:
    return "|".join(
        (
            f"DECIDE_USE_CANONICAL_GATE={_format_bool(flags.get('DECIDE_USE_CANONICAL_GATE'))}",
            f"CROSS_MARKET_POOL_ENABLED={_format_bool(flags.get('CROSS_MARKET_POOL_ENABLED'))}",
            f"MAX_PORTFOLIO_USAGE_PCT={_format_ratio(flags.get('MAX_PORTFOLIO_USAGE_PCT'))}",
            f"MAX_EVENT_CONCENTRATION_PCT={_format_ratio(flags.get('MAX_EVENT_CONCENTRATION_PCT'))}",
        )
    )


def build_rollout_cohort_metadata(trading: Any) -> Dict[str, Any]:
    """Return the exact rollout cohort implied by the current trading config."""

    flags = {
        "DECIDE_USE_CANONICAL_GATE": bool(
            getattr(trading, "decide_use_canonical_gate", False)
        ),
        "CROSS_MARKET_POOL_ENABLED": bool(
            getattr(trading, "cross_market_pool_enabled", False)
        ),
        "MAX_PORTFOLIO_USAGE_PCT": _safe_float(
            getattr(trading, "max_portfolio_usage_pct", 1.0), 1.0
        ),
        "MAX_EVENT_CONCENTRATION_PCT": _safe_float(
            getattr(trading, "max_event_concentration_pct", 1.0), 1.0
        ),
    }
    return {
        "schema_version": ROLLOUT_COHORT_SCHEMA_VERSION,
        "id": _cohort_id(flags),
        "flags": flags,
    }


def normalize_rollout_cohort(value: Any) -> Optional[Dict[str, Any]]:
    """Normalize stored rollout cohort metadata from JSON/dict/string values."""

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            return {
                "schema_version": ROLLOUT_COHORT_SCHEMA_VERSION,
                "id": text,
                "flags": {},
            }
        return normalize_rollout_cohort(parsed)

    if not isinstance(value, Mapping):
        return None

    raw_flags = value.get("flags")
    flags = dict(raw_flags) if isinstance(raw_flags, Mapping) else {}
    cohort_id = str(value.get("id") or value.get("cohort_id") or "").strip()
    if not cohort_id and all(name in flags for name in ROLLOUT_FLAG_NAMES):
        cohort_id = _cohort_id(flags)
    if not cohort_id:
        return None
    try:
        schema_version = int(value.get("schema_version") or ROLLOUT_COHORT_SCHEMA_VERSION)
    except (TypeError, ValueError):
        schema_version = ROLLOUT_COHORT_SCHEMA_VERSION
    return {
        "schema_version": schema_version,
        "id": cohort_id,
        "flags": flags,
    }


def extract_rollout_cohort(payload: Any) -> Optional[Dict[str, Any]]:
    """Extract cohort metadata from a decision, gate snapshot, or evidence payload."""

    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError):
            return normalize_rollout_cohort(payload)

    if not isinstance(payload, Mapping):
        return None

    for key in ("rollout_cohort", "rolloutCohort", "cohort"):
        cohort = normalize_rollout_cohort(payload.get(key))
        if cohort is not None:
            return cohort

    gate_snapshot = payload.get("gate_snapshot") or payload.get("gateSnapshot")
    if isinstance(gate_snapshot, Mapping):
        cohort = extract_rollout_cohort(gate_snapshot)
        if cohort is not None:
            return cohort

    return None


def rollout_cohort_id(value: Any) -> Optional[str]:
    cohort = normalize_rollout_cohort(value) or extract_rollout_cohort(value)
    if cohort is None:
        return None
    cohort_id = str(cohort.get("id") or "").strip()
    return cohort_id or None


def attach_rollout_cohort_to_payload(payload_json: Any, trading: Any) -> Any:
    """Attach the current cohort to a JSON object string, preserving invalid input."""

    if isinstance(payload_json, Mapping):
        payload = dict(payload_json)
        payload.setdefault("rollout_cohort", build_rollout_cohort_metadata(trading))
        return payload
    if not isinstance(payload_json, str) or not payload_json.strip():
        return payload_json
    try:
        payload = json.loads(payload_json)
    except (TypeError, ValueError):
        return payload_json
    if not isinstance(payload, dict):
        return payload_json
    payload.setdefault("rollout_cohort", build_rollout_cohort_metadata(trading))
    return json.dumps(payload, default=str)
