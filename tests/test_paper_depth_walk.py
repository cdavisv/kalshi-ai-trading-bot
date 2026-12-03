"""Paper entry fills must be priced off real offers.

Kalshi's orderbook lists only resting bids per side; the offers for YES are the
NO bids mirrored (``ask = 1 - bid``). A paper buy that read the YES list as
asks "filled" at the cheapest YES bid (often $0.01), inventing profit.
"""

from __future__ import annotations

import pytest

from src.jobs.execute import _normalize_book_levels, _simulate_fok_depth_walk

# Real-format book: YES bids 0.40 / 0.39 / 0.01, NO bids 0.56 / 0.55.
# => best YES ask is 1 - 0.56 = 0.44 (10 contracts), then 0.45 (40).
BOOK = {
    "yes": [[0.01, 500], [0.39, 25], [0.40, 12]],
    "no": [[0.55, 40], [0.56, 10]],
}


def test_yes_asks_are_derived_from_no_bids():
    assert _normalize_book_levels(BOOK, "YES", ascending=True) == [(0.44, 10.0), (0.45, 40.0)]


def test_no_asks_are_derived_from_yes_bids():
    assert _normalize_book_levels(BOOK, "NO", ascending=True) == [(0.60, 12.0), (0.61, 25.0), (0.99, 500.0)]


def test_paper_buy_fills_at_the_offer_not_at_the_cheapest_bid():
    summary = _simulate_fok_depth_walk(orderbook=BOOK, side="YES", quantity=20, best_ask=0.44)
    assert summary["can_fill"] is True
    assert summary["average_price"] == pytest.approx((10 * 0.44 + 10 * 0.45) / 20)
    assert summary["average_price"] > 0.40  # never below the best YES bid


def test_fill_is_rejected_when_offers_within_one_tick_are_too_thin():
    summary = _simulate_fok_depth_walk(orderbook=BOOK, side="YES", quantity=80, best_ask=0.44)
    assert summary["can_fill"] is False
    assert summary["filled_quantity"] == 50


def test_dollar_string_and_cent_formats_are_both_understood():
    dollars = {"no_dollars": [["0.5600", "10.00"]], "yes_dollars": [["0.4000", "12.00"]]}
    cents = {"no": [[56, 10]], "yes": [[40, 12]]}
    assert _normalize_book_levels(dollars, "YES", ascending=True) == [(0.44, 10.0)]
    assert _normalize_book_levels(cents, "YES", ascending=True) == [(0.44, 10.0)]


def test_one_sided_book_has_no_offers_to_lift():
    assert _normalize_book_levels({"yes": [[0.40, 12]]}, "YES", ascending=True) == []
    assert _simulate_fok_depth_walk(orderbook={"yes": [[0.40, 12]]}, side="YES", quantity=5)["can_fill"] is False


# --- weather scan sanity guards (same file: both protect paper P&L honesty) ---
def _weather_candidate(entry_price: float, win_probability: float):
    from src.jobs.weather_scan import WeatherScanCandidate

    return WeatherScanCandidate(
        event_ticker="KXHIGHNY-26NOV18", market_ticker="KXHIGHNY-26NOV18-B62.5", title="NYC high", side="YES",
        entry_price=entry_price, model_yes_probability=win_probability, side_win_probability=win_probability,
        net_edge=win_probability - entry_price, gross_edge=win_probability - entry_price, quality=0.95, lead_days=0.0,
        method="conditioned_ensemble", station_verified=True, kelly_fraction=0.03, diagnostics={},
    )


@pytest.mark.parametrize(
    "entry_price, win_probability",
    [
        (0.01, 0.99),  # "certain" winner priced as worthless: a data problem, not an edge
        (0.50, 0.90),  # model 40 points above the market
        (0.03, 0.20),  # lottery ticket below the price band
        (0.97, 0.99),  # near-certain contract above the price band
    ],
)
def test_weather_scan_refuses_implausible_candidates_before_touching_the_account(entry_price, win_probability):
    import asyncio

    from src.jobs.weather_scan import _execute_candidate

    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"guard should have refused before using {name}")

    market = {"ticker": "KXHIGHNY-26NOV18-B62.5", "yes_bid_dollars": "0.0000", "yes_ask_dollars": f"{entry_price:.4f}"}
    opened = asyncio.run(
        _execute_candidate(
            candidate=_weather_candidate(entry_price, win_probability), market=market,
            db_manager=Untouchable(), kalshi_client=Untouchable(), live_mode=False,
        )
    )
    assert opened is False


def test_temperature_kind_follows_the_question_not_the_rules_boilerplate():
    from src.data.weather_adapter import _extract_temperature_kind

    high_market = (
        "Will the maximum temperature be >65 on Nov 18, 2026? If the maximum temperature recorded at New York City "
        "is greater than 65 ... the official and final value used to determine this market is the "
        "maximum/minimum temperature as reported by the Weather Company."
    )
    assert _extract_temperature_kind(high_market) == "high"
    assert _extract_temperature_kind(high_market.replace("maximum temperature", "minimum temperature")) == "low"
    assert _extract_temperature_kind("Rain in NYC this month?") is None
