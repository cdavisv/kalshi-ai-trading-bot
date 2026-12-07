"""
Pytest bootstrap for local repo imports and opt-in live Kalshi tests.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--live-kalshi",
        action="store_true",
        default=False,
        help="Run opt-in tests that talk to the real or demo Kalshi API.",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "live_kalshi: test requires Kalshi credentials and network access",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    run_live = config.getoption("--live-kalshi") or os.getenv("RUN_LIVE_KALSHI_TESTS", "").lower() == "true"
    if run_live:
        return

    skip_live = pytest.mark.skip(reason="requires --live-kalshi or RUN_LIVE_KALSHI_TESTS=true")
    for item in items:
        if "live_kalshi" in item.keywords:
            item.add_marker(skip_live)


@pytest.fixture(autouse=True)
def _no_saved_weather_ml_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests hermetic: never pick up a weather ML model trained on this machine."""
    try:
        import src.ml.weather_model as weather_model
    except Exception:
        return
    monkeypatch.setattr(weather_model, "get_predictor", lambda *args, **kwargs: None)
