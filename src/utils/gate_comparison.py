"""Replay persisted BUY intents through the legacy and canonical decide gates."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional, Tuple

import aiosqlite

from src.config.settings import settings
from src.utils.database import DatabaseManager, Market
from src.utils.probability_engine import (
    blend_with_market,
    clamp_probability,
    disagreement_edge_padding,
    evaluate_trade_intent,
    fee_aware_ev,
    shrink_toward_half,
    side_win_probability,
)


DEFAULT_LOOKBACK_DAYS = 14
DEFAULT_LIMIT = 50


@dataclass
class GateReplayInput:
    """One persisted trade intent with enough data to replay both gates."""

    decision_id: Optional[int]
    created_at: datetime
    run_id: Optional[str]
    strategy: str
    step: str
    market_ticker: str
    title: str
    side: str
    confidence: float
    fair_yes_probability: float
    ensemble_disagreement: Optional[float]
    entry_price: float
    market_yes_probability: float
    volume: int
    expiry_hours: float
    category: str
    price_source: str
    fair_source: str

    def to_market(self) -> Market:
        no_price = self.entry_price if self.side == "NO" else 1.0 - self.market_yes_probability
        if self.side == "YES":
            no_price = 1.0 - self.entry_price
        return Market(
            market_id=self.market_ticker,
            title=self.title,
            yes_price=self.market_yes_probability,
            no_price=clamp_probability(no_price),
            volume=int(self.volume),
            expiration_ts=int(self.created_at.timestamp() + max(self.expiry_hours, 0.1) * 3600),
            category=self.category,
            status="active",
            last_updated=self.created_at.replace(tzinfo=None),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "created_at": self.created_at.isoformat(),
            "run_id": self.run_id,
            "strategy": self.strategy,
            "step": self.step,
            "market_ticker": self.market_ticker,
            "title": self.title,
            "side": self.side,
            "confidence": self.confidence,
            "fair_yes_probability": self.fair_yes_probability,
            "ensemble_disagreement": self.ensemble_disagreement,
            "entry_price": self.entry_price,
            "market_yes_probability": self.market_yes_probability,
            "volume": self.volume,
            "expiry_hours": self.expiry_hours,
            "category": self.category,
            "price_source": self.price_source,
            "fair_source": self.fair_source,
        }


@dataclass
class GateVerdict:
    """Comparable output from one gate implementation."""

    approved: bool
    reason: str
    win_probability: float
    net_edge: float
    gross_edge: float
    fees: float
    effective_min_net_edge: Optional[float]
    details: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "approved": self.approved,
            "reason": self.reason,
            "win_probability": self.win_probability,
            "net_edge": self.net_edge,
            "gross_edge": self.gross_edge,
            "fees": self.fees,
            "effective_min_net_edge": self.effective_min_net_edge,
            "details": self.details,
        }


@dataclass
class GateComparison:
    """Legacy-vs-canonical verdict for one replayed input."""

    replay_input: GateReplayInput
    legacy: GateVerdict
    canonical: GateVerdict

    @property
    def flipped(self) -> bool:
        return bool(self.legacy.approved) != bool(self.canonical.approved)

    @property
    def flip_type(self) -> str:
        if self.legacy.approved and self.canonical.approved:
            return "both_approved"
        if not self.legacy.approved and not self.canonical.approved:
            return "both_rejected"
        if self.legacy.approved:
            return "legacy_only"
        return "canonical_only"

    @property
    def probability_delta(self) -> float:
        return self.canonical.win_probability - self.legacy.win_probability

    @property
    def net_edge_delta(self) -> float:
        return self.canonical.net_edge - self.legacy.net_edge

    def to_dict(self) -> Dict[str, Any]:
        return {
            "input": self.replay_input.to_dict(),
            "legacy": self.legacy.to_dict(),
            "canonical": self.canonical.to_dict(),
            "flipped": self.flipped,
            "flip_type": self.flip_type,
            "probability_delta": self.probability_delta,
            "net_edge_delta": self.net_edge_delta,
        }


def _safe_json(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _safe_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(numeric):
        return default
    return numeric


def _price_probability(value: Any) -> Optional[float]:
    numeric = _safe_float(value)
    if numeric is None:
        return None
    if 1.0 < numeric <= 100.0:
        numeric /= 100.0
    if 0.0 < numeric < 1.0:
        return clamp_probability(numeric)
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


def _nested_payload(payload: Mapping[str, Any], key: str) -> Optional[Any]:
    snapshot = payload.get("gate_snapshot")
    if isinstance(snapshot, Mapping) and key in snapshot:
        return snapshot.get(key)
    return payload.get(key)


def _extract_fair_yes(payload: Mapping[str, Any]) -> Tuple[Optional[float], str]:
    for key, source in (
        ("fair_yes_probability", "payload.fair_yes_probability"),
        ("model_yes_probability", "payload.model_yes_probability"),
    ):
        value = _price_probability(_nested_payload(payload, key))
        if value is not None:
            return value, source

    side = str(payload.get("side") or "").upper()
    side_win = _price_probability(payload.get("side_win_probability"))
    if side_win is not None and side in {"YES", "NO"}:
        return (side_win if side == "YES" else 1.0 - side_win), "payload.side_win_probability"
    return None, "missing"


def _member_disagreement(payload: Mapping[str, Any]) -> Optional[float]:
    members = _nested_payload(payload, "member_probabilities")
    if not isinstance(members, list):
        return None
    probabilities: List[float] = []
    for member in members:
        if not isinstance(member, Mapping):
            continue
        value = _price_probability(
            member.get("probability", member.get("yes_probability"))
        )
        if value is not None:
            probabilities.append(value)
    if not probabilities:
        return None
    mean = sum(probabilities) / len(probabilities)
    variance = sum((value - mean) ** 2 for value in probabilities) / len(probabilities)
    return math.sqrt(variance)


def _extract_disagreement(payload: Mapping[str, Any]) -> Optional[float]:
    for key in (
        "ensemble_disagreement",
        "fair_yes_disagreement",
        "disagreement",
    ):
        value = _safe_float(_nested_payload(payload, key))
        if value is not None and value >= 0.0:
            return value
    return _member_disagreement(payload)


def _book_mid(bid: Any, ask: Any) -> Optional[float]:
    bid_price = _price_probability(bid)
    ask_price = _price_probability(ask)
    if bid_price is not None and ask_price is not None and bid_price <= ask_price:
        return clamp_probability((bid_price + ask_price) / 2.0)
    return bid_price or ask_price


def _derive_prices(
    row: Mapping[str, Any],
    payload: Mapping[str, Any],
    side: str,
) -> Tuple[Optional[float], Optional[float], str]:
    payload_entry = _price_probability(_nested_payload(payload, "entry_price"))
    if payload_entry is not None:
        market_yes = _price_probability(
            _nested_payload(payload, "market_yes_probability")
        )
        if market_yes is None:
            market_yes = payload_entry if side == "YES" else 1.0 - payload_entry
        return payload_entry, clamp_probability(market_yes), "payload.entry_price"

    row_limit = _price_probability(row.get("limit_price"))
    if row_limit is not None:
        return row_limit, row_limit if side == "YES" else 1.0 - row_limit, "row.limit_price"

    snap_yes = _book_mid(row.get("snap_yes_bid"), row.get("snap_yes_ask"))
    snap_no = _book_mid(row.get("snap_no_bid"), row.get("snap_no_ask"))
    if snap_yes is not None:
        if side == "YES":
            return snap_yes, snap_yes, "market_snapshots.mid"
        if snap_no is not None:
            return snap_no, snap_yes, "market_snapshots.mid"
        return 1.0 - snap_yes, snap_yes, "market_snapshots.mid"

    market_yes = _price_probability(row.get("market_yes_price"))
    market_no = _price_probability(row.get("market_no_price"))
    if market_yes is not None:
        if side == "YES":
            return market_yes, market_yes, "markets.current"
        if market_no is not None:
            return market_no, market_yes, "markets.current"
        return 1.0 - market_yes, market_yes, "markets.current"

    return None, None, "missing"


def _expiry_hours_at(created_at: datetime, expiration_ts: Any) -> float:
    expiry = _safe_float(expiration_ts)
    if expiry is None or expiry <= 0:
        return 24.0 * 7.0
    return max(0.1, (expiry - created_at.timestamp()) / 3600.0)


def _extract_category(row: Mapping[str, Any]) -> str:
    for key in ("focus_type", "market_category"):
        value = str(row.get(key) or "").strip()
        if value:
            return value
    try:
        from src.strategies.category_scorer import infer_category

        return infer_category(
            str(row.get("market_ticker") or ""),
            str(row.get("title") or ""),
        )
    except Exception:
        return "unknown"


def _build_input_from_row(row: Mapping[str, Any]) -> Tuple[Optional[GateReplayInput], str]:
    created_at = _parse_timestamp(row.get("created_at"))
    if created_at is None:
        return None, "missing_created_at"
    ticker = str(row.get("market_ticker") or "").strip()
    if not ticker:
        return None, "missing_market_ticker"
    side = str(row.get("side") or "").upper()
    if side not in {"YES", "NO"}:
        return None, "missing_side"

    payload = _safe_json(row.get("payload_json"))
    fair_yes, fair_source = _extract_fair_yes(payload)
    if fair_yes is None:
        return None, "missing_fair_yes_probability"

    entry_price, market_yes, price_source = _derive_prices(row, payload, side)
    if entry_price is None or market_yes is None:
        return None, "missing_entry_price"

    confidence = _safe_float(row.get("confidence"), _safe_float(payload.get("confidence"), 0.0))
    volume = int(_safe_float(row.get("market_volume"), _safe_float(payload.get("volume"), 0.0)) or 0)
    title = str(row.get("title") or row.get("market_title") or ticker)
    return GateReplayInput(
        decision_id=int(row["id"]) if row.get("id") is not None else None,
        created_at=created_at,
        run_id=row.get("run_id"),
        strategy=str(row.get("strategy") or "unknown"),
        step=str(row.get("step") or "unknown"),
        market_ticker=ticker,
        title=title,
        side=side,
        confidence=float(confidence or 0.0),
        fair_yes_probability=float(fair_yes),
        ensemble_disagreement=_extract_disagreement(payload),
        entry_price=float(entry_price),
        market_yes_probability=float(market_yes),
        volume=volume,
        expiry_hours=_expiry_hours_at(created_at, row.get("market_expiration_ts")),
        category=_extract_category(row),
        price_source=price_source,
        fair_source=fair_source,
    ), "ok"


async def _load_replay_inputs(
    db_path: str,
    *,
    limit: int,
    days: int,
    strategy: str,
    step: Optional[str],
    now: datetime,
) -> Tuple[List[GateReplayInput], Dict[str, Any]]:
    cutoff = now - timedelta(days=max(1, int(days)))
    scan_limit = max(int(limit), 1) * 5
    where = [
        "LOWER(COALESCE(d.action, '')) = 'buy'",
        "datetime(d.created_at) >= datetime(?)",
    ]
    params: List[Any] = [cutoff.isoformat()]
    if strategy and strategy.lower() != "all":
        where.append("LOWER(COALESCE(d.strategy, '')) = LOWER(?)")
        params.append(strategy)
    if step:
        where.append("LOWER(COALESCE(d.step, '')) = LOWER(?)")
        params.append(step)

    query = f"""
        SELECT
            d.id, d.created_at, d.run_id, d.step, d.strategy, d.market_ticker,
            d.title, d.focus_type, d.action, d.side, d.confidence, d.edge_pct,
            d.limit_price, d.payload_json,
            m.title AS market_title, m.yes_price AS market_yes_price,
            m.no_price AS market_no_price, m.volume AS market_volume,
            m.expiration_ts AS market_expiration_ts, m.category AS market_category,
            (
                SELECT s.yes_bid FROM market_snapshots s
                WHERE s.ticker = d.market_ticker
                  AND datetime(s.timestamp) <= datetime(d.created_at)
                ORDER BY datetime(s.timestamp) DESC, s.id DESC
                LIMIT 1
            ) AS snap_yes_bid,
            (
                SELECT s.yes_ask FROM market_snapshots s
                WHERE s.ticker = d.market_ticker
                  AND datetime(s.timestamp) <= datetime(d.created_at)
                ORDER BY datetime(s.timestamp) DESC, s.id DESC
                LIMIT 1
            ) AS snap_yes_ask,
            (
                SELECT s.no_bid FROM market_snapshots s
                WHERE s.ticker = d.market_ticker
                  AND datetime(s.timestamp) <= datetime(d.created_at)
                ORDER BY datetime(s.timestamp) DESC, s.id DESC
                LIMIT 1
            ) AS snap_no_bid,
            (
                SELECT s.no_ask FROM market_snapshots s
                WHERE s.ticker = d.market_ticker
                  AND datetime(s.timestamp) <= datetime(d.created_at)
                ORDER BY datetime(s.timestamp) DESC, s.id DESC
                LIMIT 1
            ) AS snap_no_ask
        FROM live_trade_decisions d
        LEFT JOIN markets m ON m.market_id = d.market_ticker
        WHERE {" AND ".join(where)}
        ORDER BY datetime(d.created_at) DESC, d.id DESC
        LIMIT ?
    """
    params.append(scan_limit)

    rows: List[Mapping[str, Any]] = []
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(query, tuple(params))
        rows = [dict(row) for row in await cursor.fetchall()]

    inputs: List[GateReplayInput] = []
    skipped: Dict[str, int] = {}
    scanned_by_strategy: Dict[str, int] = {}
    for row in rows:
        scanned_by_strategy[str(row.get("strategy") or "unknown")] = (
            scanned_by_strategy.get(str(row.get("strategy") or "unknown"), 0) + 1
        )
        replay_input, reason = _build_input_from_row(row)
        if replay_input is None:
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        inputs.append(replay_input)
        if len(inputs) >= max(1, int(limit)):
            break

    return inputs, {
        "scanned_rows": len(rows),
        "scanned_by_strategy": dict(sorted(scanned_by_strategy.items())),
        "skipped_rows": sum(skipped.values()),
        "skipped_by_reason": dict(sorted(skipped.items())),
    }


async def _category_assessment(
    db_manager: DatabaseManager,
    replay_input: GateReplayInput,
) -> Dict[str, Any]:
    try:
        from src.jobs.decide import _get_category_assessment

        return await _get_category_assessment(db_manager, replay_input.to_market())
    except Exception:
        return {
            "category": replay_input.category,
            "score": None,
            "allocation_pct": None,
            "blocked": False,
        }


async def _market_yes_prior(
    db_manager: DatabaseManager,
    replay_input: GateReplayInput,
) -> float:
    market_yes = clamp_probability(replay_input.market_yes_probability)
    if not bool(getattr(settings.trading, "market_prior_calibration_enabled", True)):
        return market_yes
    try:
        from src.utils.market_prior import adjusted_market_yes_probability

        adjusted, _segment = await adjusted_market_yes_probability(
            db_manager,
            market_yes,
            replay_input.expiry_hours,
        )
        return clamp_probability(adjusted)
    except Exception:
        return market_yes


async def _legacy_verdict(
    db_manager: DatabaseManager,
    replay_input: GateReplayInput,
    category_assessment: Mapping[str, Any],
) -> GateVerdict:
    from src.jobs.decide import _apply_ml_meta_model, _get_decision_calibration_slope
    from src.utils.edge_filter import EdgeFilter

    side = replay_input.side
    market_prob = replay_input.entry_price
    fair_yes = replay_input.fair_yes_probability

    slope = await _get_decision_calibration_slope(db_manager)
    shrunk_yes = shrink_toward_half(fair_yes, slope)
    side_prob = side_win_probability(shrunk_yes, side)
    side_prob = await _apply_ml_meta_model(
        db_manager,
        side_win_probability=side_prob,
        entry_price=replay_input.entry_price,
        side=side,
        confidence=replay_input.confidence,
    )
    adjusted_yes = side_prob if side == "YES" else 1.0 - side_prob
    prior = await _market_yes_prior(db_manager, replay_input)
    blended_yes = blend_with_market(
        adjusted_yes,
        prior,
        model_weight=float(
            getattr(settings.ensemble, "market_blend_model_weight", 0.65) or 0.65
        ),
    )
    win_probability = side_win_probability(blended_yes, side)
    should_trade, reason, edge_result = EdgeFilter.should_trade_market(
        ai_probability=win_probability,
        market_probability=market_prob,
        confidence=replay_input.confidence,
        additional_filters=None,
        category_score=category_assessment.get("score"),
        extra_required_edge=disagreement_edge_padding(replay_input.ensemble_disagreement),
    )
    if should_trade and edge_result.edge_magnitude <= 0:
        should_trade = False
        reason = (
            f"Estimated win probability {win_probability:.2f} does not exceed the "
            f"{side} price {market_prob:.2f} - no positive edge"
        )

    ev = fee_aware_ev(
        win_probability=win_probability,
        entry_price=replay_input.entry_price,
        side=side,
        maker=False,
    )
    return GateVerdict(
        approved=bool(should_trade),
        reason=reason,
        win_probability=float(win_probability),
        net_edge=float(ev.net_edge),
        gross_edge=float(ev.gross_edge),
        fees=float(ev.entry_fee_per_contract + ev.exit_fee_per_contract),
        effective_min_net_edge=None,
        details={
            "calibration_slope": slope,
            "market_yes_prior": prior,
            "shrunk_yes_probability": shrunk_yes,
            "blended_yes_probability": blended_yes,
            "edge_filter_edge": edge_result.edge_magnitude,
            "edge_filter_required_padding": disagreement_edge_padding(
                replay_input.ensemble_disagreement
            ),
            "edge_filter_net_edge_after_fees": edge_result.net_edge_after_fees,
        },
    )


async def _canonical_verdict(
    db_manager: DatabaseManager,
    replay_input: GateReplayInput,
    category_assessment: Mapping[str, Any],
) -> GateVerdict:
    from src.jobs.decide import (
        _apply_ml_meta_model,
        _decide_category_edge_surcharge,
        _get_decision_calibration_slope,
    )

    side = replay_input.side
    side_prob = side_win_probability(
        clamp_probability(replay_input.fair_yes_probability),
        side,
    )
    side_prob = await _apply_ml_meta_model(
        db_manager,
        side_win_probability=side_prob,
        entry_price=replay_input.entry_price,
        side=side,
        confidence=replay_input.confidence,
    )
    gate_fair_yes = clamp_probability(side_prob if side == "YES" else 1.0 - side_prob)
    prior = await _market_yes_prior(db_manager, replay_input)
    slope = await _get_decision_calibration_slope(
        db_manager,
        market_type=category_assessment.get("category"),
    )
    edge_multipliers = dict(
        getattr(settings.trading, "category_min_net_edge_multipliers", {}) or {}
    )
    category_label = str(category_assessment.get("category") or "default").lower()
    edge_multiplier = float(
        edge_multipliers.get(category_label, edge_multipliers.get("default", 1.0))
    )
    base_min_edge = float(getattr(settings.trading, "live_trade_min_net_edge", 0.02) or 0.0)
    surcharge = _decide_category_edge_surcharge(prior, category_assessment.get("score"))
    min_net_edge = max(0.0, base_min_edge * edge_multiplier) + surcharge

    gate = evaluate_trade_intent(
        fair_yes_probability=gate_fair_yes,
        side=side,
        entry_price=replay_input.entry_price,
        market_yes_probability=prior,
        model_blend_weight=float(
            getattr(settings.ensemble, "market_blend_model_weight", 0.65) or 0.65
        ),
        calibration_slope=slope,
        maker=False,
        min_net_edge=min_net_edge,
        disagreement=replay_input.ensemble_disagreement,
    )
    ev = gate["ev"]
    return GateVerdict(
        approved=bool(gate["approved"]),
        reason=f"canonical EV gate: {gate['reason']}",
        win_probability=float(gate["win_probability"]),
        net_edge=float(ev.net_edge),
        gross_edge=float(ev.gross_edge),
        fees=float(ev.entry_fee_per_contract + ev.exit_fee_per_contract),
        effective_min_net_edge=float(gate["effective_min_net_edge"]),
        details={
            "calibration_slope": slope,
            "market_yes_prior": prior,
            "gate_fair_yes_probability": gate_fair_yes,
            "shrunk_yes_probability": gate["shrunk_yes_probability"],
            "blended_yes_probability": gate["blended_yes_probability"],
            "base_min_net_edge": base_min_edge,
            "category_edge_multiplier": edge_multiplier,
            "category_edge_surcharge": surcharge,
            "disagreement_edge_padding": gate["disagreement_edge_padding"],
        },
    )


async def compare_gate_input(
    db_manager: DatabaseManager,
    replay_input: GateReplayInput,
) -> GateComparison:
    """Replay one input through both deterministic gate paths."""

    category_assessment = await _category_assessment(db_manager, replay_input)
    legacy = await _legacy_verdict(db_manager, replay_input, category_assessment)
    canonical = await _canonical_verdict(db_manager, replay_input, category_assessment)
    return GateComparison(replay_input=replay_input, legacy=legacy, canonical=canonical)


def _summarize(comparisons: List[GateComparison]) -> Dict[str, Any]:
    counts = {
        "both_approved": 0,
        "both_rejected": 0,
        "legacy_only": 0,
        "canonical_only": 0,
    }
    for comparison in comparisons:
        counts[comparison.flip_type] += 1

    flips = counts["legacy_only"] + counts["canonical_only"]
    probability_deltas = [c.probability_delta for c in comparisons]
    net_edge_deltas = [c.net_edge_delta for c in comparisons]
    return {
        "total_compared": len(comparisons),
        "flips": flips,
        "flip_rate": flips / len(comparisons) if comparisons else 0.0,
        **counts,
        "avg_probability_delta": (
            sum(probability_deltas) / len(probability_deltas)
            if probability_deltas
            else 0.0
        ),
        "avg_net_edge_delta": (
            sum(net_edge_deltas) / len(net_edge_deltas) if net_edge_deltas else 0.0
        ),
        "max_abs_probability_delta": (
            max(abs(value) for value in probability_deltas) if probability_deltas else 0.0
        ),
        "max_abs_net_edge_delta": (
            max(abs(value) for value in net_edge_deltas) if net_edge_deltas else 0.0
        ),
    }


def _recommendation(comparisons: List[GateComparison], summary: Mapping[str, Any]) -> Dict[str, str]:
    directional_count = sum(
        1 for comparison in comparisons if comparison.replay_input.strategy == "directional_trading"
    )
    if not comparisons:
        return {
            "status": "insufficient_data",
            "detail": "No compatible BUY intents with fair probabilities were found in the selected window.",
        }
    if directional_count == 0:
        return {
            "status": "insufficient_decide_evidence",
            "detail": (
                "No directional_trading decide.py BUY-intent rows were found; "
                "treat this as compatible-gate evidence only, then collect a shadow "
                "directional_trading sample before enabling live."
            ),
        }
    if int(summary.get("flips", 0)) > 0:
        return {
            "status": "shadow_probe_required",
            "detail": (
                "The canonical flag changes approvals on recent decide.py inputs; "
                "shadow is appropriate, live enablement needs operator review of flips."
            ),
        }
    return {
        "status": "low_observed_drift",
        "detail": (
            "No approval flips were observed on recent decide.py inputs; shadow enablement "
            "is reasonable while continuing to monitor probability and edge deltas."
        ),
    }


async def build_gate_comparison_report(
    db_manager: DatabaseManager,
    *,
    limit: int = DEFAULT_LIMIT,
    days: int = DEFAULT_LOOKBACK_DAYS,
    strategy: str = "all",
    step: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Build a structured compare-gates report from persisted recent inputs."""

    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)

    inputs, load_stats = await _load_replay_inputs(
        db_manager.db_path,
        limit=max(1, int(limit)),
        days=max(1, int(days)),
        strategy=strategy or "all",
        step=step,
        now=now,
    )
    comparisons: List[GateComparison] = []
    for replay_input in inputs:
        comparisons.append(await compare_gate_input(db_manager, replay_input))

    summary = _summarize(comparisons)
    price_sources: Dict[str, int] = {}
    fair_sources: Dict[str, int] = {}
    strategy_counts: Dict[str, int] = {}
    for comparison in comparisons:
        replay_input = comparison.replay_input
        price_sources[replay_input.price_source] = price_sources.get(replay_input.price_source, 0) + 1
        fair_sources[replay_input.fair_source] = fair_sources.get(replay_input.fair_source, 0) + 1
        strategy_counts[replay_input.strategy] = strategy_counts.get(replay_input.strategy, 0) + 1

    report = {
        "generated_at": now.isoformat(),
        "window_days": max(1, int(days)),
        "limit": max(1, int(limit)),
        "strategy_filter": strategy or "all",
        "step_filter": step,
        "decide_use_canonical_gate": bool(
            getattr(settings.trading, "decide_use_canonical_gate", False)
        ),
        "load_stats": load_stats,
        "input_sources": {
            "price_sources": dict(sorted(price_sources.items())),
            "fair_sources": dict(sorted(fair_sources.items())),
            "compatible_by_strategy": dict(sorted(strategy_counts.items())),
        },
        "summary": summary,
        "recommendation": _recommendation(comparisons, summary),
        "comparisons": [comparison.to_dict() for comparison in comparisons],
        "rollout_caveat": (
            "DECIDE_USE_CANONICAL_GATE is default-off because it changes the "
            "standard decide.py BUY gate; use this replay in shadow/backtest "
            "before enabling live."
        ),
    }
    return report


def _fmt_pct(value: Any, digits: int = 1) -> str:
    try:
        return f"{float(value) * 100.0:.{digits}f}%"
    except (TypeError, ValueError):
        return "n/a"


def _fmt_cents(value: Any, digits: int = 1) -> str:
    try:
        return f"{float(value) * 100.0:.{digits}f}c"
    except (TypeError, ValueError):
        return "n/a"


def render_gate_comparison_report(report: Mapping[str, Any]) -> str:
    """Render a compact operator-facing compare-gates report."""

    summary = report.get("summary", {}) if isinstance(report.get("summary"), Mapping) else {}
    load_stats = report.get("load_stats", {}) if isinstance(report.get("load_stats"), Mapping) else {}
    sources = report.get("input_sources", {}) if isinstance(report.get("input_sources"), Mapping) else {}
    recommendation = (
        report.get("recommendation", {})
        if isinstance(report.get("recommendation"), Mapping)
        else {}
    )
    lines = [
        "COMPARE DECISION GATES",
        "=" * 72,
        (
            f"Window: last {report.get('window_days')}d | "
            f"strategy={report.get('strategy_filter')} | "
            f"step={report.get('step_filter') or 'any'} | "
            f"DECIDE_USE_CANONICAL_GATE={'ON' if report.get('decide_use_canonical_gate') else 'off'}"
        ),
        (
            f"Rows: compared={summary.get('total_compared', 0)} "
            f"scanned={load_stats.get('scanned_rows', 0)} "
            f"skipped={load_stats.get('skipped_rows', 0)}"
        ),
        (
            f"Approvals: both_yes={summary.get('both_approved', 0)} "
            f"both_no={summary.get('both_rejected', 0)} "
            f"legacy_only={summary.get('legacy_only', 0)} "
            f"canonical_only={summary.get('canonical_only', 0)} "
            f"flips={summary.get('flips', 0)} ({_fmt_pct(summary.get('flip_rate', 0.0))})"
        ),
        (
            f"Deltas: avg dP={_fmt_pct(summary.get('avg_probability_delta', 0.0), 2)} "
            f"avg dEdge={_fmt_cents(summary.get('avg_net_edge_delta', 0.0), 2)} "
            f"max |dP|={_fmt_pct(summary.get('max_abs_probability_delta', 0.0), 2)} "
            f"max |dEdge|={_fmt_cents(summary.get('max_abs_net_edge_delta', 0.0), 2)}"
        ),
        (
            f"Recommendation: {recommendation.get('status', 'unknown')} - "
            f"{recommendation.get('detail', '')}"
        ),
    ]

    price_sources = sources.get("price_sources", {}) if isinstance(sources, Mapping) else {}
    fair_sources = sources.get("fair_sources", {}) if isinstance(sources, Mapping) else {}
    strategy_counts = (
        sources.get("compatible_by_strategy", {}) if isinstance(sources, Mapping) else {}
    )
    if strategy_counts:
        lines.append(f"Compatible strategies: {strategy_counts}")
    if price_sources or fair_sources:
        lines.append(f"Input sources: price={price_sources or {}} fair={fair_sources or {}}")
    skipped = load_stats.get("skipped_by_reason", {})
    if skipped:
        lines.append(f"Skipped: {skipped}")

    comparisons = list(report.get("comparisons") or [])
    flips = [item for item in comparisons if item.get("flipped")]
    if flips:
        lines.extend(["", "Flipped Trades"])
        lines.append(
            "id  created              type            side price fair  legacy->canon  dP     dEdge  ticker"
        )
        for item in flips[:20]:
            inp = item.get("input", {})
            legacy = item.get("legacy", {})
            canonical = item.get("canonical", {})
            created = str(inp.get("created_at") or "")[:19].replace("T", " ")
            verdict = (
                ("Y" if legacy.get("approved") else "N")
                + "->"
                + ("Y" if canonical.get("approved") else "N")
            )
            lines.append(
                f"{str(inp.get('decision_id') or ''):<3} "
                f"{created:<19} "
                f"{str(item.get('flip_type')):<15} "
                f"{str(inp.get('side') or ''):<4} "
                f"{_fmt_cents(inp.get('entry_price'), 0):>5} "
                f"{_fmt_pct(inp.get('fair_yes_probability'), 0):>5} "
                f"{verdict:^13} "
                f"{_fmt_pct(item.get('probability_delta'), 1):>6} "
                f"{_fmt_cents(item.get('net_edge_delta'), 1):>7} "
                f"{str(inp.get('market_ticker') or '')[:28]}"
            )
        if len(flips) > 20:
            lines.append(f"... {len(flips) - 20} more flips omitted; use --json for all rows.")

    if comparisons:
        lines.extend(["", "Largest Probability Deltas"])
        ranked = sorted(
            comparisons,
            key=lambda item: abs(float(item.get("probability_delta") or 0.0)),
            reverse=True,
        )
        lines.append("id  type            legacyP canonP dP     legacyEdge canonEdge ticker")
        for item in ranked[:10]:
            inp = item.get("input", {})
            legacy = item.get("legacy", {})
            canonical = item.get("canonical", {})
            lines.append(
                f"{str(inp.get('decision_id') or ''):<3} "
                f"{str(item.get('flip_type')):<15} "
                f"{_fmt_pct(legacy.get('win_probability'), 1):>7} "
                f"{_fmt_pct(canonical.get('win_probability'), 1):>6} "
                f"{_fmt_pct(item.get('probability_delta'), 1):>6} "
                f"{_fmt_cents(legacy.get('net_edge'), 1):>10} "
                f"{_fmt_cents(canonical.get('net_edge'), 1):>9} "
                f"{str(inp.get('market_ticker') or '')[:28]}"
            )

    lines.extend(["", str(report.get("rollout_caveat") or "")])
    lines.append("=" * 72)
    return "\n".join(lines)

