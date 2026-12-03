import json
from datetime import datetime, timedelta, timezone

import aiosqlite
import pytest

import cli
from src.config.settings import settings
from src.utils.database import DatabaseManager, LiveTradeDecision, Market
from src.utils.gate_comparison import (
    build_gate_comparison_report,
    render_gate_comparison_report,
)


pytestmark = pytest.mark.asyncio


async def _seed_category_score(db_path: str, category: str = "NCAAB") -> None:
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS category_scores (
                category        TEXT PRIMARY KEY,
                score           REAL NOT NULL DEFAULT 50.0,
                win_count       INTEGER NOT NULL DEFAULT 0,
                total_count     INTEGER NOT NULL DEFAULT 0,
                total_pnl       REAL NOT NULL DEFAULT 0.0,
                recent_trend    REAL NOT NULL DEFAULT 0.0,
                last_updated    TEXT NOT NULL,
                blocked         INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await db.execute(
            """
            INSERT OR REPLACE INTO category_scores (
                category, score, win_count, total_count, total_pnl,
                recent_trend, last_updated, blocked
            ) VALUES (?, 75.0, 75, 100, 10.0, 0.0, ?, 0)
            """,
            (category, datetime.now(timezone.utc).isoformat()),
        )
        await db.commit()


async def _seed_compare_row(
    db: DatabaseManager,
    *,
    now: datetime,
    ticker: str,
    yes_price: float,
    confidence: float,
    fair_yes: float,
) -> None:
    await db.upsert_markets(
        [
            Market(
                market_id=ticker,
                title=f"Gate compare {ticker}",
                yes_price=yes_price,
                no_price=1.0 - yes_price,
                volume=5000,
                expiration_ts=int((now + timedelta(days=2)).timestamp()),
                category="NCAAB",
                status="active",
                last_updated=now.replace(tzinfo=None),
            )
        ]
    )
    await db.add_live_trade_decision(
        LiveTradeDecision(
            created_at=now,
            run_id=f"run-{ticker}",
            step="decision",
            strategy="directional_trading",
            market_ticker=ticker,
            title=f"Gate compare {ticker}",
            focus_type="NCAAB",
            action="buy",
            side="YES",
            confidence=confidence,
            payload_json=json.dumps({"fair_yes_probability": fair_yes}),
        )
    )


async def test_compare_gates_reports_legacy_and_canonical_flips(tmp_path, monkeypatch):
    now = datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc)
    db_path = str(tmp_path / "compare.db")
    db = DatabaseManager(db_path=db_path)
    await db.initialize()
    await _seed_category_score(db_path)

    monkeypatch.setattr(settings.trading, "market_prior_calibration_enabled", False, raising=False)
    monkeypatch.setattr(settings.trading, "calibration_shrink_enabled", False, raising=False)
    monkeypatch.setattr(settings.trading, "ml_meta_model_enabled", False, raising=False)
    monkeypatch.setattr(settings.trading, "live_trade_min_net_edge", 0.02, raising=False)
    monkeypatch.setattr(
        settings.trading,
        "category_min_net_edge_multipliers",
        {"default": 1.0, "ncaab": 1.0},
        raising=False,
    )
    monkeypatch.setattr(settings.ensemble, "market_blend_model_weight", 0.65, raising=False)

    await _seed_compare_row(
        db,
        now=now,
        ticker="KXNCAAB-LEGACYONLY",
        yes_price=0.20,
        confidence=0.85,
        fair_yes=0.26,
    )
    await _seed_compare_row(
        db,
        now=now,
        ticker="KXNCAAB-CANONONLY",
        yes_price=0.60,
        confidence=0.50,
        fair_yes=0.68,
    )

    report = await build_gate_comparison_report(
        db,
        limit=10,
        days=1,
        strategy="directional_trading",
        now=now,
    )

    assert report["summary"]["total_compared"] == 2
    assert report["summary"]["flips"] == 2
    assert report["summary"]["legacy_only"] == 1
    assert report["summary"]["canonical_only"] == 1
    assert report["recommendation"]["status"] == "shadow_probe_required"

    by_ticker = {
        item["input"]["market_ticker"]: item for item in report["comparisons"]
    }
    assert by_ticker["KXNCAAB-LEGACYONLY"]["legacy"]["approved"] is True
    assert by_ticker["KXNCAAB-LEGACYONLY"]["canonical"]["approved"] is False
    assert by_ticker["KXNCAAB-CANONONLY"]["legacy"]["approved"] is False
    assert by_ticker["KXNCAAB-CANONONLY"]["canonical"]["approved"] is True
    assert by_ticker["KXNCAAB-CANONONLY"]["probability_delta"] == pytest.approx(0.0)
    assert by_ticker["KXNCAAB-LEGACYONLY"]["net_edge_delta"] == pytest.approx(0.0)

    rendered = render_gate_comparison_report(report)
    assert "COMPARE DECISION GATES" in rendered
    assert "legacy_only=1" in rendered
    assert "canonical_only=1" in rendered
    assert "Flipped Trades" in rendered
    assert "KXNCAAB-LEGACYONLY" in rendered
    assert "KXNCAAB-CANONONLY" in rendered


async def test_compare_gates_reports_missing_directional_evidence(tmp_path, monkeypatch):
    now = datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc)
    db = DatabaseManager(db_path=str(tmp_path / "weather_only.db"))
    await db.initialize()

    monkeypatch.setattr(settings.trading, "market_prior_calibration_enabled", False, raising=False)
    monkeypatch.setattr(settings.trading, "calibration_shrink_enabled", False, raising=False)
    monkeypatch.setattr(settings.trading, "ml_meta_model_enabled", False, raising=False)

    await _seed_compare_row(
        db,
        now=now,
        ticker="KXWEATHERLIKE",
        yes_price=0.20,
        confidence=0.85,
        fair_yes=0.30,
    )
    async with aiosqlite.connect(db.db_path) as conn:
        await conn.execute(
            "UPDATE live_trade_decisions SET strategy = 'weather_scan', step = 'scan'"
        )
        await conn.commit()

    report = await build_gate_comparison_report(db, limit=5, days=1, strategy="all", now=now)

    assert report["summary"]["total_compared"] == 1
    assert report["input_sources"]["compatible_by_strategy"] == {"weather_scan": 1}
    assert report["recommendation"]["status"] == "insufficient_decide_evidence"


async def test_compare_gates_parser_accepts_shadow_evidence_options():
    parser = cli.build_parser()

    args = parser.parse_args(
        [
            "compare-gates",
            "--days",
            "3",
            "--limit",
            "7",
            "--strategy",
            "directional_trading",
            "--step",
            "decision",
            "--json",
        ]
    )

    assert args.command == "compare-gates"
    assert args.days == 3
    assert args.limit == 7
    assert args.strategy == "directional_trading"
    assert args.step == "decision"
    assert args.json is True
