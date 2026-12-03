from __future__ import annotations

from datetime import datetime, timedelta, timezone

import aiosqlite
import pytest

from src.jobs.weather_scan_readiness import evaluate_weather_scan_live_readiness
from src.utils.database import DatabaseManager


pytestmark = pytest.mark.asyncio


async def _insert_weather_scan_decisions(
    db_path,
    *,
    now: datetime,
    count: int,
    age_hours: int = 2,
) -> None:
    created_at = (now - timedelta(hours=age_hours)).isoformat()
    async with aiosqlite.connect(db_path) as db:
        await db.executemany(
            """
            INSERT INTO live_trade_decisions (
                created_at, run_id, step, strategy, status, event_ticker,
                market_ticker, title, focus_type, action, side, confidence,
                edge_pct, limit_price, paper_trade, live_trade, summary, rationale,
                payload_json
            ) VALUES (?, ?, 'scan', 'weather_scan', 'completed', ?, ?, ?,
                      'weather', 'buy', 'YES', 0.82, 0.05, 0.41, 1, 0, ?, ?, ?)
            """,
            [
                (
                    created_at,
                    f"weather-scan-run-{idx // 3}",
                    f"KXHIGHNY-26JUN{idx:02d}",
                    f"KXHIGHNY-26JUN{idx:02d}-B70.5",
                    f"Weather bucket {idx}",
                    f"candidate {idx}",
                    "deterministic weather model",
                    '{"net_edge": 0.05}',
                )
                for idx in range(count)
            ],
        )
        await db.commit()


async def _insert_weather_scan_settlements(
    db_path,
    *,
    now: datetime,
    outcomes: list[int],
    recent_count: int,
    win_ev: float,
    loss_ev: float,
) -> None:
    rows = []
    for idx, outcome in enumerate(outcomes):
        predicted = 0.9 if outcome else 0.1
        brier = (predicted - outcome) ** 2
        realized_ev = win_ev if outcome else loss_ev
        if idx < recent_count:
            settled_at = now - timedelta(days=idx % 7)
        else:
            settled_at = now - timedelta(days=21 + idx)
        rows.append(
            (
                f"KXHIGHNY-26JUN{idx:02d}-B70.5",
                "weather_scan",
                "Weather",
                "weather",
                predicted,
                outcome,
                brier,
                realized_ev,
                realized_ev,
                "trade_logs",
                settled_at.isoformat(),
                "{}",
            )
        )

    async with aiosqlite.connect(db_path) as db:
        await db.executemany(
            """
            INSERT INTO settlement_calibration (
                market_id, strategy, category, market_type, predicted_probability,
                outcome, brier_score, realized_ev, pnl, source, settled_at,
                payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        await db.commit()


async def test_weather_scan_readiness_passes_with_fresh_profitable_samples(tmp_path):
    db_path = tmp_path / "ready.db"
    manager = DatabaseManager(db_path=str(db_path))
    await manager.initialize()
    now = datetime.now(timezone.utc)

    await _insert_weather_scan_decisions(db_path, now=now, count=12, age_hours=2)
    await _insert_weather_scan_settlements(
        db_path,
        now=now,
        outcomes=([1] * 18) + ([0] * 12),
        recent_count=10,
        win_ev=1.00,
        loss_ev=-0.50,
    )

    report = await evaluate_weather_scan_live_readiness(
        db_manager=manager,
        refresh_calibration=False,
    )

    assert report.ready is True
    assert report.recommendation.startswith("PASS")
    assert report.all_time.samples == 30
    assert report.all_time.win_rate == pytest.approx(0.60)
    assert report.all_time.total_realized_ev == pytest.approx(12.0)
    assert report.all_time.average_brier_score == pytest.approx(0.01)
    assert report.decision_coverage.latest_decision_age_hours is not None
    assert all(check.passed for check in report.checks)


async def test_weather_scan_readiness_fails_when_evidence_is_thin_and_stale(tmp_path):
    db_path = tmp_path / "not_ready.db"
    manager = DatabaseManager(db_path=str(db_path))
    await manager.initialize()
    now = datetime.now(timezone.utc)

    await _insert_weather_scan_decisions(db_path, now=now, count=2, age_hours=96)
    await _insert_weather_scan_settlements(
        db_path,
        now=now,
        outcomes=[1, 0, 0, 0, 0],
        recent_count=5,
        win_ev=0.25,
        loss_ev=-1.00,
    )

    report = await evaluate_weather_scan_live_readiness(
        db_manager=manager,
        refresh_calibration=False,
    )

    failed_checks = {check.name for check in report.checks if not check.passed}
    assert report.ready is False
    assert report.recommendation.startswith("FAIL")
    assert "scan_decision_freshness" in failed_checks
    assert "settled_sample_size" in failed_checks
    assert "win_rate" in failed_checks
    assert "realized_ev" in failed_checks
    assert "recent_sample_size" in failed_checks
    assert "recent_realized_ev" in failed_checks
