import json
from datetime import datetime, timedelta, timezone

import aiosqlite
import pytest

import cli
from src.config.settings import settings
from src.utils.database import DatabaseManager
from src.utils.rollout_readiness import (
    build_rollout_readiness_report,
    render_rollout_readiness_report,
)


pytestmark = pytest.mark.asyncio


def _rollout_cohort(*, canonical: bool = False, cross_market: bool = False) -> dict:
    flags = {
        "DECIDE_USE_CANONICAL_GATE": canonical,
        "CROSS_MARKET_POOL_ENABLED": cross_market,
        "MAX_PORTFOLIO_USAGE_PCT": 0.9,
        "MAX_EVENT_CONCENTRATION_PCT": 0.12,
    }
    return {
        "schema_version": 1,
        "id": (
            f"DECIDE_USE_CANONICAL_GATE={'on' if canonical else 'off'}|"
            f"CROSS_MARKET_POOL_ENABLED={'on' if cross_market else 'off'}|"
            "MAX_PORTFOLIO_USAGE_PCT=0.9000|"
            "MAX_EVENT_CONCENTRATION_PCT=0.1200"
        ),
        "flags": flags,
    }


async def _seed_calibration_rows(db_path: str, now: datetime, *, count: int = 35) -> None:
    cohort = _rollout_cohort()
    async with aiosqlite.connect(db_path) as db:
        for index in range(count):
            predicted = 0.8 if index % 2 == 0 else 0.2
            outcome = 1 if index % 2 == 0 else 0
            settled_at = (now - timedelta(days=index % 3)).isoformat()
            await db.execute(
                """
                INSERT INTO settlement_calibration (
                    market_id, strategy, category, market_type,
                    predicted_probability, outcome, brier_score,
                    realized_ev, pnl, source, settled_at, payload_json
                ) VALUES (?, 'live_trade', 'sports', 'sports', ?, ?, ?, 0, 0,
                          'trade_logs', ?, ?)
                """,
                (
                    f"KXREADY-{index}",
                    predicted,
                    outcome,
                    (predicted - outcome) ** 2,
                    settled_at,
                    json.dumps(
                        {
                            "predicted_source": "live_decision_fair_probability",
                            "rollout_cohort": cohort,
                        }
                    ),
                ),
            )
        await db.commit()


async def _seed_shadow_drift(db_path: str, now: datetime, *, count: int = 3) -> None:
    cohort = _rollout_cohort()
    async with aiosqlite.connect(db_path) as db:
        for index in range(count):
            market_id = f"KXDRIFT-{index}"
            cursor = await db.execute(
                """
                INSERT INTO positions (
                    market_id, side, entry_price, quantity, timestamp, rationale,
                    confidence, entry_fee, contracts_cost, entry_order_id, live,
                    status, strategy
                ) VALUES (?, 'yes', 0.50, 10, ?, 'drift seed', 0.8, 0, 0,
                          NULL, 1, 'open', 'live_trade')
                """,
                (market_id, now.isoformat()),
            )
            position_id = int(cursor.lastrowid)
            await db.execute(
                """
                INSERT INTO shadow_orders (
                    strategy, market_id, side, action, price, quantity, status,
                    live, order_id, placed_at, filled_at, filled_price,
                    expected_profit, target_price, position_id, rollout_cohort,
                    payload_json
                ) VALUES (
                    'live_trade', ?, 'yes', 'buy', 0.45, 10, 'filled',
                    0, NULL, ?, ?, 0.45, NULL, NULL, ?, ?, ?
                )
                """,
                (
                    market_id,
                    now.isoformat(),
                    now.isoformat(),
                    position_id,
                    cohort["id"],
                    json.dumps({"rollout_cohort": cohort}),
                ),
            )
        await db.commit()


async def test_rollout_readiness_reports_active_evidence(tmp_path, monkeypatch):
    now = datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc)
    db_path = str(tmp_path / "rollout.db")
    db = DatabaseManager(db_path=db_path)
    await db.initialize()

    monkeypatch.setattr(settings.trading, "decide_use_canonical_gate", False, raising=False)
    monkeypatch.setattr(settings.trading, "cross_market_pool_enabled", False, raising=False)
    monkeypatch.setattr(settings.trading, "max_portfolio_usage_pct", 0.9, raising=False)
    monkeypatch.setattr(settings.trading, "max_event_concentration_pct", 0.12, raising=False)
    monkeypatch.setattr(settings.trading, "market_prior_calibration_enabled", True, raising=False)
    monkeypatch.setattr(settings.trading, "calibration_shrink_enabled", True, raising=False)
    monkeypatch.setattr(settings.trading, "shadow_drift_auto_pause_enabled", True, raising=False)
    monkeypatch.setattr(settings.trading, "shadow_drift_min_matched_entries", 3, raising=False)
    monkeypatch.setattr(
        settings.trading, "shadow_drift_max_avg_abs_entry_delta_cents", 2.0, raising=False
    )
    monkeypatch.setattr(
        settings.trading, "shadow_drift_max_total_entry_cost_delta_usd", 25.0, raising=False
    )

    await db.replace_market_prior_models(
        [
            {
                "segment": "global",
                "intercept": 0.1,
                "slope": 1.2,
                "n_train": 800,
                "n_holdout": 200,
                "train_brier_model": 0.20,
                "train_brier_identity": 0.22,
                "holdout_brier_model": 0.21,
                "holdout_brier_identity": 0.23,
                "active": True,
            }
        ]
    )
    await _seed_calibration_rows(db_path, now)
    await _seed_shadow_drift(db_path, now)

    report = await build_rollout_readiness_report(
        db,
        recent_days=7,
        calibration_limit=500,
        now=now,
    )

    flags = {flag["name"]: flag for flag in report["flags"]}
    assert flags["DECIDE_USE_CANONICAL_GATE"]["status"] == "off"
    assert flags["MAX_PORTFOLIO_USAGE_PCT"]["status"] == "enabled"
    assert report["market_prior"]["status"] == "active"
    assert report["market_prior"]["active_segments"] == ["global"]
    assert report["calibration"]["status"] == "active"
    assert report["calibration"]["sample_count"] == 35
    assert report["calibration"]["recent_sample_count"] == 35
    assert report["calibration"]["predicted_source_counts"] == {
        "live_decision_fair_probability": 35
    }
    assert report["calibration"]["cohorts"][0]["id"] == _rollout_cohort()["id"]
    assert report["calibration"]["cohorts"][0]["sample_count"] == 35
    assert report["shadow_drift"]["status"] == "breach"
    assert report["shadow_drift"]["matched_position_entries"] == 3
    assert report["shadow_drift"]["avg_abs_entry_price_delta_cents"] == pytest.approx(5.0)
    assert report["shadow_drift"]["cohorts"][0]["id"] == _rollout_cohort()["id"]
    assert report["shadow_drift"]["cohorts"][0]["breaches"] == [
        "avg_abs_entry_delta"
    ]
    assert report["cohort_rollup"][0]["id"] == _rollout_cohort()["id"]
    assert report["cohort_rollup"][0]["safe_to_enable_next"] is False
    assert report["cohort_rollup"][0]["blockers"] == ["drift_avg_abs_entry_delta"]

    rendered = render_rollout_readiness_report(report)
    assert "JUNE 19 EV-GATE ROLLOUT READINESS" in rendered
    assert "Market-Prior Calibration: ACTIVE" in rendered
    assert "Shadow Drift Evidence: BREACH" in rendered
    assert "Cohort Rollup" in rendered


async def test_rollout_readiness_marks_market_prior_fail_closed(tmp_path, monkeypatch):
    db = DatabaseManager(db_path=str(tmp_path / "fail_closed.db"))
    await db.initialize()
    monkeypatch.setattr(settings.trading, "market_prior_calibration_enabled", True, raising=False)

    report = await build_rollout_readiness_report(db)

    assert report["market_prior"]["status"] == "fail_closed"
    assert report["market_prior"]["active"] is False
    assert report["market_prior"]["fail_closed"] is True


async def test_rollout_readiness_parser_accepts_json_mode():
    parser = cli.build_parser()

    args = parser.parse_args(
        ["rollout-readiness", "--days", "3", "--strategy", "all", "--json"]
    )

    assert args.command == "rollout-readiness"
    assert args.days == 3
    assert args.strategy == "all"
    assert args.json is True
