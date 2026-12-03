from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import cli
import src.clients.kalshi_client as kalshi_client_module
import src.jobs.execute as execute_module
import src.utils.live_enable_preflight as preflight
from src.clients.kalshi_client import KalshiClient
from src.jobs.execute import execute_position
from src.utils.database import Position


pytestmark = pytest.mark.asyncio


class _FakeDb:
    db_path = ":memory:"

    async def initialize(self) -> None:
        return None


class _DummyAsyncClient:
    def __init__(self, *args, **kwargs) -> None:
        pass

    async def aclose(self) -> None:
        return None


class _FakeWeatherReport:
    def __init__(self, *, ready: bool, failed_check: str | None = None) -> None:
        self.ready = ready
        self.checks = []
        if failed_check is not None:
            self.checks.append(
                SimpleNamespace(
                    name=failed_check,
                    passed=False,
                    observed="0",
                    threshold=">= 1",
                    detail="seeded failing check",
                )
            )

    def to_dict(self):
        return {
            "ready": self.ready,
            "checks": [
                {
                    "name": check.name,
                    "passed": check.passed,
                    "observed": check.observed,
                    "threshold": check.threshold,
                    "detail": check.detail,
                }
                for check in self.checks
            ],
        }


def _ready_rollout_report():
    return {
        "flags": [
            {"name": "DECIDE_USE_CANONICAL_GATE", "value": True, "detail": "on"},
            {"name": "CROSS_MARKET_POOL_ENABLED", "value": True, "detail": "on"},
        ],
        "market_prior": {
            "enabled": True,
            "active": True,
            "fail_closed": False,
            "status": "active",
            "reason": "active",
        },
        "calibration": {"status": "active", "reason": "active"},
        "shadow_drift": {
            "enabled": True,
            "status": "within_threshold",
            "reason": "within threshold",
        },
    }


def _fail_closed_rollout_report():
    report = _ready_rollout_report()
    report["market_prior"] = {
        "enabled": True,
        "active": False,
        "fail_closed": True,
        "status": "fail_closed",
        "reason": "no active market_prior_models rows",
    }
    return report


def _blocking_preflight_report():
    return preflight.LiveEnablePreflightReport(
        generated_at="2026-06-21T00:00:00+00:00",
        live_trading_enabled=True,
        weather_scan_live=False,
        live_order_requested=True,
        weather_ready=False,
        rollout_ready=True,
        ready=False,
        action="block",
        findings=[
            preflight.LiveEnablePreflightFinding(
                name="weather_scan.settled_sample_size",
                passed=False,
                severity=preflight.BLOCK,
                detail="seeded block",
            )
        ],
        blocking_reasons=["weather_scan.settled_sample_size: seeded block"],
        warning_reasons=[],
        weather_report={"ready": False},
        rollout_report=_ready_rollout_report(),
    )


async def test_live_enable_preflight_blocks_live_order_when_reports_fail(monkeypatch):
    monkeypatch.setattr(
        preflight,
        "evaluate_weather_scan_live_readiness",
        AsyncMock(return_value=_FakeWeatherReport(ready=False, failed_check="settled_sample_size")),
    )
    monkeypatch.setattr(
        preflight,
        "build_rollout_readiness_report",
        AsyncMock(return_value=_fail_closed_rollout_report()),
    )
    settings_obj = SimpleNamespace(
        trading=SimpleNamespace(live_trading_enabled=True),
        weather=SimpleNamespace(scan_live=False),
    )

    report = await preflight.evaluate_live_enable_preflight(
        db_manager=_FakeDb(),
        settings_obj=settings_obj,
        live_order_requested=True,
        refresh_calibration=False,
    )

    assert report.ready is False
    assert report.action == "block"
    assert report.weather_ready is False
    assert report.rollout_ready is False
    rendered = preflight.render_live_enable_preflight_report(report)
    assert "LIVE ENABLE PREFLIGHT FAILED CLOSED" in rendered
    assert "weather_scan.settled_sample_size" in rendered
    assert "rollout.market_prior" in rendered


async def test_live_enable_preflight_warns_when_weather_live_flag_is_set(monkeypatch):
    monkeypatch.setattr(
        preflight,
        "evaluate_weather_scan_live_readiness",
        AsyncMock(return_value=_FakeWeatherReport(ready=False, failed_check="recent_brier_score")),
    )
    monkeypatch.setattr(
        preflight,
        "build_rollout_readiness_report",
        AsyncMock(return_value=_ready_rollout_report()),
    )
    settings_obj = SimpleNamespace(
        trading=SimpleNamespace(live_trading_enabled=False),
        weather=SimpleNamespace(scan_live=True),
    )

    report = await preflight.evaluate_live_enable_preflight(
        db_manager=_FakeDb(),
        settings_obj=settings_obj,
        live_order_requested=False,
        refresh_calibration=False,
    )

    assert report.ready is False
    assert report.action == "warn"
    assert report.weather_scan_live is True
    rendered = preflight.render_live_enable_preflight_report(report)
    assert "LIVE ENABLE PREFLIGHT WARNING" in rendered
    assert "weather_scan.recent_brier_score" in rendered


async def test_execute_position_fail_closes_live_entry_before_order(monkeypatch):
    preflight_mock = AsyncMock(return_value=False)
    monkeypatch.setattr(
        execute_module,
        "_live_enable_preflight_allows_order",
        preflight_mock,
    )
    kalshi_client = SimpleNamespace(
        get_market=AsyncMock(),
        place_order=AsyncMock(),
    )
    position = Position(
        market_id="KX-PREFLIGHT-BLOCK",
        side="YES",
        entry_price=0.50,
        quantity=3,
        timestamp=datetime.now(),
        id=17,
        strategy="live_trade",
    )

    result = await execute_position(
        position=position,
        live_mode=True,
        db_manager=SimpleNamespace(),
        kalshi_client=kalshi_client,
    )

    assert result is False
    preflight_mock.assert_awaited_once()
    kalshi_client.get_market.assert_not_awaited()
    kalshi_client.place_order.assert_not_awaited()


async def test_kalshi_client_place_order_fail_closes_before_http(monkeypatch):
    monkeypatch.setattr(kalshi_client_module.httpx, "AsyncClient", _DummyAsyncClient)
    monkeypatch.setattr(KalshiClient, "_load_private_key", lambda self: None)
    client = KalshiClient(api_key="test-key", base_url="https://demo-api.kalshi.co")
    request_mock = AsyncMock()
    monkeypatch.setattr(client, "_make_authenticated_request", request_mock)
    monkeypatch.setattr(
        preflight,
        "ensure_live_enable_preflight_passes",
        AsyncMock(side_effect=preflight.LiveEnablePreflightError(_blocking_preflight_report())),
    )

    with pytest.raises(preflight.LiveEnablePreflightError):
        await client.place_order(
            ticker="TEST-1",
            client_order_id="abc",
            side="yes",
            action="buy",
            count=1,
            type_="limit",
            yes_price_dollars="0.5000",
        )

    request_mock.assert_not_awaited()


async def test_live_enable_preflight_parser_accepts_command():
    parser = cli.build_parser()

    args = parser.parse_args(
        [
            "live-enable-preflight",
            "--days",
            "3",
            "--calibration-limit",
            "50",
            "--no-refresh",
            "--live-order",
            "--warn-only",
            "--json",
        ]
    )

    assert args.command == "live-enable-preflight"
    assert args.days == 3
    assert args.calibration_limit == 50
    assert args.no_refresh is True
    assert args.live_order is True
    assert args.warn_only is True
    assert args.json is True
