"""Readiness checks for enabling live weather-scan execution."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

import aiosqlite

from src.utils.calibration_metrics import expected_calibration_error


WEATHER_SCAN_STRATEGY = "weather_scan"


@dataclass(frozen=True)
class WeatherScanReadinessThresholds:
    """Hard-coded activation thresholds for WEATHER_SCAN_LIVE."""

    min_settled_samples: int = 30
    min_win_rate: float = 0.55
    min_total_realized_ev: float = 0.0
    max_brier_score: float = 0.22
    max_expected_calibration_error: float = 0.12
    recent_window_days: int = 14
    min_recent_settled_samples: int = 8
    min_recent_win_rate: float = 0.50
    min_recent_realized_ev: float = 0.0
    max_recent_brier_score: float = 0.24
    max_latest_decision_age_hours: int = 72


DEFAULT_WEATHER_SCAN_READINESS_THRESHOLDS = WeatherScanReadinessThresholds()


@dataclass(frozen=True)
class WeatherScanWindowMetrics:
    samples: int
    wins: int
    losses: int
    win_rate: Optional[float]
    total_realized_ev: float
    average_realized_ev: Optional[float]
    average_brier_score: Optional[float]
    expected_calibration_error: Optional[float]
    average_predicted_probability: Optional[float]
    first_settled_at: Optional[str]
    latest_settled_at: Optional[str]


@dataclass(frozen=True)
class WeatherScanDecisionCoverage:
    decisions: int
    distinct_runs: int
    distinct_markets: int
    recent_decisions: int
    latest_decision_at: Optional[str]
    latest_decision_age_hours: Optional[float]
    average_candidate_edge: Optional[float]


@dataclass(frozen=True)
class WeatherScanReadinessCheck:
    name: str
    passed: bool
    observed: str
    threshold: str
    detail: str


@dataclass(frozen=True)
class WeatherScanReadinessReport:
    generated_at: str
    refreshed_calibration_rows: Optional[int]
    thresholds: WeatherScanReadinessThresholds
    decision_coverage: WeatherScanDecisionCoverage
    all_time: WeatherScanWindowMetrics
    recent: WeatherScanWindowMetrics
    checks: List[WeatherScanReadinessCheck]
    ready: bool
    recommendation: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class _SettlementRow:
    predicted_probability: float
    outcome: int
    brier_score: float
    realized_ev: float
    settled_at: Optional[datetime]


@dataclass(frozen=True)
class _DecisionRow:
    run_id: str
    market_ticker: str
    edge: Optional[float]
    created_at: Optional[datetime]


def _parse_datetime(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _format_timestamp(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _coerce_float(value: Any) -> Optional[float]:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if numeric != numeric:
        return None
    return numeric


def _extract_payload_edge(payload_json: Any) -> Optional[float]:
    if not payload_json:
        return None
    try:
        payload = json.loads(str(payload_json))
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return _coerce_float(payload.get("net_edge"))


async def _table_exists(db: aiosqlite.Connection, table_name: str) -> bool:
    cursor = await db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    )
    return await cursor.fetchone() is not None


async def _load_settlement_rows(db_path: str) -> List[_SettlementRow]:
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        if not await _table_exists(db, "settlement_calibration"):
            return []
        cursor = await db.execute(
            """
            SELECT predicted_probability, outcome, brier_score,
                   COALESCE(realized_ev, pnl, 0) AS realized_ev,
                   settled_at
            FROM settlement_calibration
            WHERE LOWER(COALESCE(NULLIF(strategy, ''), 'unknown')) = ?
              AND predicted_probability IS NOT NULL
              AND outcome IS NOT NULL
            ORDER BY datetime(settled_at) DESC, id DESC
            """,
            (WEATHER_SCAN_STRATEGY,),
        )
        rows = await cursor.fetchall()

    settled: List[_SettlementRow] = []
    for row in rows:
        predicted = _coerce_float(row["predicted_probability"])
        if predicted is None or not (0.0 <= predicted <= 1.0):
            continue
        outcome = 1 if int(row["outcome"] or 0) else 0
        brier = _coerce_float(row["brier_score"])
        if brier is None:
            brier = (predicted - outcome) ** 2
        settled.append(
            _SettlementRow(
                predicted_probability=predicted,
                outcome=outcome,
                brier_score=brier,
                realized_ev=float(row["realized_ev"] or 0.0),
                settled_at=_parse_datetime(row["settled_at"]),
            )
        )
    return settled


async def _load_decision_rows(db_path: str) -> List[_DecisionRow]:
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        if not await _table_exists(db, "live_trade_decisions"):
            return []
        cursor = await db.execute(
            """
            SELECT run_id, market_ticker, edge_pct, payload_json, created_at
            FROM live_trade_decisions
            WHERE LOWER(COALESCE(NULLIF(strategy, ''), 'unknown')) = ?
            ORDER BY datetime(created_at) DESC, id DESC
            """,
            (WEATHER_SCAN_STRATEGY,),
        )
        rows = await cursor.fetchall()

    decisions: List[_DecisionRow] = []
    for row in rows:
        edge = _coerce_float(row["edge_pct"])
        if edge is None:
            edge = _extract_payload_edge(row["payload_json"])
        decisions.append(
            _DecisionRow(
                run_id=str(row["run_id"] or ""),
                market_ticker=str(row["market_ticker"] or ""),
                edge=edge,
                created_at=_parse_datetime(row["created_at"]),
            )
        )
    return decisions


def _summarize_window(rows: Sequence[_SettlementRow]) -> WeatherScanWindowMetrics:
    samples = len(rows)
    wins = sum(1 for row in rows if row.outcome == 1)
    losses = samples - wins
    predicted_samples = [(row.predicted_probability, row.outcome) for row in rows]
    settled_dates = sorted(row.settled_at for row in rows if row.settled_at is not None)

    if samples == 0:
        return WeatherScanWindowMetrics(
            samples=0,
            wins=0,
            losses=0,
            win_rate=None,
            total_realized_ev=0.0,
            average_realized_ev=None,
            average_brier_score=None,
            expected_calibration_error=None,
            average_predicted_probability=None,
            first_settled_at=None,
            latest_settled_at=None,
        )

    return WeatherScanWindowMetrics(
        samples=samples,
        wins=wins,
        losses=losses,
        win_rate=wins / samples,
        total_realized_ev=sum(row.realized_ev for row in rows),
        average_realized_ev=sum(row.realized_ev for row in rows) / samples,
        average_brier_score=sum(row.brier_score for row in rows) / samples,
        expected_calibration_error=expected_calibration_error(predicted_samples),
        average_predicted_probability=(
            sum(row.predicted_probability for row in rows) / samples
        ),
        first_settled_at=_format_timestamp(settled_dates[0]) if settled_dates else None,
        latest_settled_at=_format_timestamp(settled_dates[-1]) if settled_dates else None,
    )


def _summarize_decisions(
    decisions: Sequence[_DecisionRow],
    *,
    now: datetime,
    recent_window_days: int,
) -> WeatherScanDecisionCoverage:
    dated = [decision for decision in decisions if decision.created_at is not None]
    latest = max((decision.created_at for decision in dated), default=None)
    recent_cutoff = now - timedelta(days=max(1, recent_window_days))
    edges = [decision.edge for decision in decisions if decision.edge is not None]

    return WeatherScanDecisionCoverage(
        decisions=len(decisions),
        distinct_runs=len({decision.run_id for decision in decisions if decision.run_id}),
        distinct_markets=len(
            {decision.market_ticker for decision in decisions if decision.market_ticker}
        ),
        recent_decisions=sum(
            1
            for decision in dated
            if decision.created_at is not None and decision.created_at >= recent_cutoff
        ),
        latest_decision_at=_format_timestamp(latest),
        latest_decision_age_hours=(
            max((now - latest).total_seconds() / 3600.0, 0.0)
            if latest is not None
            else None
        ),
        average_candidate_edge=(sum(edges) / len(edges) if edges else None),
    )


def _value_or_fail(value: Optional[float], predicate) -> bool:
    return value is not None and predicate(value)


def _percent(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def _money(value: Optional[float]) -> str:
    return "n/a" if value is None else f"${value:+.2f}"


def _score(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def _make_checks(
    *,
    thresholds: WeatherScanReadinessThresholds,
    coverage: WeatherScanDecisionCoverage,
    all_time: WeatherScanWindowMetrics,
    recent: WeatherScanWindowMetrics,
) -> List[WeatherScanReadinessCheck]:
    return [
        WeatherScanReadinessCheck(
            name="scan_decision_freshness",
            passed=_value_or_fail(
                coverage.latest_decision_age_hours,
                lambda value: value <= thresholds.max_latest_decision_age_hours,
            ),
            observed=(
                "n/a"
                if coverage.latest_decision_age_hours is None
                else f"{coverage.latest_decision_age_hours:.1f}h old"
            ),
            threshold=f"<= {thresholds.max_latest_decision_age_hours}h",
            detail="latest persisted weather_scan decision/candidate",
        ),
        WeatherScanReadinessCheck(
            name="settled_sample_size",
            passed=all_time.samples >= thresholds.min_settled_samples,
            observed=str(all_time.samples),
            threshold=f">= {thresholds.min_settled_samples}",
            detail="settled weather_scan calibration rows",
        ),
        WeatherScanReadinessCheck(
            name="win_rate",
            passed=_value_or_fail(
                all_time.win_rate, lambda value: value >= thresholds.min_win_rate
            ),
            observed=_percent(all_time.win_rate),
            threshold=f">= {thresholds.min_win_rate:.1%}",
            detail="all-time settled weather_scan win rate",
        ),
        WeatherScanReadinessCheck(
            name="realized_ev",
            passed=(
                all_time.samples > 0
                and all_time.total_realized_ev > thresholds.min_total_realized_ev
            ),
            observed=_money(all_time.total_realized_ev),
            threshold=f"> {_money(thresholds.min_total_realized_ev)}",
            detail="all-time realized_ev / settled P&L",
        ),
        WeatherScanReadinessCheck(
            name="brier_score",
            passed=_value_or_fail(
                all_time.average_brier_score,
                lambda value: value <= thresholds.max_brier_score,
            ),
            observed=_score(all_time.average_brier_score),
            threshold=f"<= {thresholds.max_brier_score:.3f}",
            detail="average forecast Brier score",
        ),
        WeatherScanReadinessCheck(
            name="calibration_ece",
            passed=_value_or_fail(
                all_time.expected_calibration_error,
                lambda value: value <= thresholds.max_expected_calibration_error,
            ),
            observed=_score(all_time.expected_calibration_error),
            threshold=f"<= {thresholds.max_expected_calibration_error:.3f}",
            detail="expected calibration error over probability buckets",
        ),
        WeatherScanReadinessCheck(
            name="recent_sample_size",
            passed=recent.samples >= thresholds.min_recent_settled_samples,
            observed=str(recent.samples),
            threshold=f">= {thresholds.min_recent_settled_samples}",
            detail=f"settled samples in the last {thresholds.recent_window_days} days",
        ),
        WeatherScanReadinessCheck(
            name="recent_win_rate",
            passed=_value_or_fail(
                recent.win_rate, lambda value: value >= thresholds.min_recent_win_rate
            ),
            observed=_percent(recent.win_rate),
            threshold=f">= {thresholds.min_recent_win_rate:.1%}",
            detail=f"win rate in the last {thresholds.recent_window_days} days",
        ),
        WeatherScanReadinessCheck(
            name="recent_realized_ev",
            passed=(
                recent.samples > 0
                and recent.total_realized_ev >= thresholds.min_recent_realized_ev
            ),
            observed=_money(recent.total_realized_ev),
            threshold=f">= {_money(thresholds.min_recent_realized_ev)}",
            detail=f"realized_ev in the last {thresholds.recent_window_days} days",
        ),
        WeatherScanReadinessCheck(
            name="recent_brier_score",
            passed=_value_or_fail(
                recent.average_brier_score,
                lambda value: value <= thresholds.max_recent_brier_score,
            ),
            observed=_score(recent.average_brier_score),
            threshold=f"<= {thresholds.max_recent_brier_score:.3f}",
            detail=f"average Brier in the last {thresholds.recent_window_days} days",
        ),
    ]


async def evaluate_weather_scan_live_readiness(
    *,
    db_manager=None,
    thresholds: WeatherScanReadinessThresholds = (
        DEFAULT_WEATHER_SCAN_READINESS_THRESHOLDS
    ),
    refresh_calibration: bool = True,
) -> WeatherScanReadinessReport:
    """Return a pass/fail report for enabling WEATHER_SCAN_LIVE."""

    from src.utils.database import DatabaseManager

    db_manager = db_manager or DatabaseManager()
    initialize = getattr(db_manager, "initialize", None)
    if callable(initialize):
        await initialize()

    refreshed_rows: Optional[int] = None
    if refresh_calibration:
        refresh = getattr(db_manager, "refresh_settlement_calibration", None)
        if callable(refresh):
            refreshed_rows = int(await refresh())

    now = datetime.now(timezone.utc)
    db_path = str(getattr(db_manager, "db_path"))
    settlements = await _load_settlement_rows(db_path)
    decisions = await _load_decision_rows(db_path)

    recent_cutoff = now - timedelta(days=max(1, thresholds.recent_window_days))
    recent_settlements = [
        row
        for row in settlements
        if row.settled_at is not None and row.settled_at >= recent_cutoff
    ]
    all_time = _summarize_window(settlements)
    recent = _summarize_window(recent_settlements)
    coverage = _summarize_decisions(
        decisions,
        now=now,
        recent_window_days=thresholds.recent_window_days,
    )
    checks = _make_checks(
        thresholds=thresholds,
        coverage=coverage,
        all_time=all_time,
        recent=recent,
    )
    ready = all(check.passed for check in checks)
    recommendation = (
        "PASS: WEATHER_SCAN_LIVE is ready to enable with small live sizing."
        if ready
        else "FAIL: keep WEATHER_SCAN_LIVE=false until the failed checks clear."
    )

    return WeatherScanReadinessReport(
        generated_at=now.isoformat(timespec="seconds"),
        refreshed_calibration_rows=refreshed_rows,
        thresholds=thresholds,
        decision_coverage=coverage,
        all_time=all_time,
        recent=recent,
        checks=checks,
        ready=ready,
        recommendation=recommendation,
    )


def format_weather_scan_readiness_report(report: WeatherScanReadinessReport) -> str:
    """Render the readiness report for the CLI."""

    lines = [
        "=" * 96,
        f"  WEATHER-SCAN LIVE READINESS  ({report.generated_at})",
        "=" * 96,
        f"  Recommendation: {report.recommendation}",
    ]
    if report.refreshed_calibration_rows is not None:
        lines.append(
            f"  Calibration refresh rows: {report.refreshed_calibration_rows}"
        )
    lines.extend(
        [
            "-" * 96,
            "  Thresholds:",
            (
                "    settled>= {t.min_settled_samples}, win_rate>= {win}, "
                "realized_ev> {ev}, Brier<= {brier}, ECE<= {ece}"
            ).format(
                t=report.thresholds,
                win=_percent(report.thresholds.min_win_rate),
                ev=_money(report.thresholds.min_total_realized_ev),
                brier=f"{report.thresholds.max_brier_score:.3f}",
                ece=f"{report.thresholds.max_expected_calibration_error:.3f}",
            ),
            (
                "    recent {days}d: samples>= {samples}, win_rate>= {win}, "
                "realized_ev>= {ev}, Brier<= {brier}; latest decision<= {hours}h"
            ).format(
                days=report.thresholds.recent_window_days,
                samples=report.thresholds.min_recent_settled_samples,
                win=_percent(report.thresholds.min_recent_win_rate),
                ev=_money(report.thresholds.min_recent_realized_ev),
                brier=f"{report.thresholds.max_recent_brier_score:.3f}",
                hours=report.thresholds.max_latest_decision_age_hours,
            ),
            "-" * 96,
            "  Evidence:",
            (
                "    decisions={decisions} runs={runs} markets={markets} "
                "recent_decisions={recent} latest={latest} avg_edge={edge}"
            ).format(
                decisions=report.decision_coverage.decisions,
                runs=report.decision_coverage.distinct_runs,
                markets=report.decision_coverage.distinct_markets,
                recent=report.decision_coverage.recent_decisions,
                latest=report.decision_coverage.latest_decision_at or "n/a",
                edge=_score(report.decision_coverage.average_candidate_edge),
            ),
            (
                "    all-time: samples={samples} wins={wins} losses={losses} "
                "win_rate={win} realized_ev={ev} avg_ev={avg_ev} "
                "Brier={brier} ECE={ece}"
            ).format(
                samples=report.all_time.samples,
                wins=report.all_time.wins,
                losses=report.all_time.losses,
                win=_percent(report.all_time.win_rate),
                ev=_money(report.all_time.total_realized_ev),
                avg_ev=_money(report.all_time.average_realized_ev),
                brier=_score(report.all_time.average_brier_score),
                ece=_score(report.all_time.expected_calibration_error),
            ),
            (
                "    recent {days}d: samples={samples} wins={wins} losses={losses} "
                "win_rate={win} realized_ev={ev} avg_ev={avg_ev} Brier={brier}"
            ).format(
                days=report.thresholds.recent_window_days,
                samples=report.recent.samples,
                wins=report.recent.wins,
                losses=report.recent.losses,
                win=_percent(report.recent.win_rate),
                ev=_money(report.recent.total_realized_ev),
                avg_ev=_money(report.recent.average_realized_ev),
                brier=_score(report.recent.average_brier_score),
            ),
            "-" * 96,
            "  Checks:",
        ]
    )
    for check in report.checks:
        marker = "PASS" if check.passed else "FAIL"
        lines.append(
            f"    [{marker}] {check.name:<24} {check.observed:<12} "
            f"threshold {check.threshold:<12} {check.detail}"
        )
    lines.append("=" * 96)
    return "\n".join(lines)
