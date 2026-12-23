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


def _event_markets():
    # Market favourite: B64.5 at ~45c YES. B66.5 is a contender at ~30c, B68.5 a long shot at ~8c.
    return [
        {"ticker": "KXHIGHNY-26NOV18-B64.5", "yes_bid_dollars": "0.4400", "yes_ask_dollars": "0.4600"},
        {"ticker": "KXHIGHNY-26NOV18-B66.5", "yes_bid_dollars": "0.2900", "yes_ask_dollars": "0.3100"},
        {"ticker": "KXHIGHNY-26NOV18-B68.5", "yes_bid_dollars": "0.0700", "yes_ask_dollars": "0.0900"},
        {"ticker": "KXHIGHNY-26NOV18-T70", "yes_bid_dollars": "0.0000", "yes_ask_dollars": "0.0000"},
    ]


def test_event_market_view_ranks_buckets_and_marks_the_favourite():
    from src.jobs.weather_scan import _event_market_view

    view = _event_market_view(_event_markets())
    assert view["KXHIGHNY-26NOV18-B64.5"]["market_favorite"] is True
    assert view["KXHIGHNY-26NOV18-B64.5"]["market_yes_rank"] == 1
    assert view["KXHIGHNY-26NOV18-B66.5"]["market_favorite"] is False
    assert view["KXHIGHNY-26NOV18-B68.5"]["market_yes_estimate"] == pytest.approx(0.08)
    assert "KXHIGHNY-26NOV18-T70" not in view  # unquoted bucket is not ranked
    assert view["KXHIGHNY-26NOV18-B68.5"]["event_bucket_count"] == 3


def _no_candidate(ticker, entry_price, win_probability):
    from src.jobs.weather_scan import _evaluate_event_probabilities

    probabilities = {
        ticker: {
            "model_yes_probability": 1.0 - win_probability,
            "quality": 0.9,
            "method": "ensemble_cdf",
            "diagnostics": {"lead_days": 1.0, "station_verified": True},
        }
    }
    markets = [dict(m) for m in _event_markets()]
    for market in markets:
        yes_bid = float(market["yes_bid_dollars"])
        market["no_ask_dollars"] = f"{1.0 - yes_bid:.4f}" if yes_bid > 0 else "0.0000"
    candidates = _evaluate_event_probabilities(
        event_ticker="KXHIGHNY-26NOV18", markets=markets, probabilities=probabilities,
        min_quality=0.5, max_lead_days=6, min_net_edge=0.03,
    )
    assert len(candidates) == 1 and candidates[0].side == "NO"
    assert candidates[0].entry_price == pytest.approx(entry_price)
    return candidates[0]


@pytest.mark.parametrize(
    "ticker, entry_price, win_probability",
    [
        ("KXHIGHNY-26NOV18-B64.5", 0.56, 0.80),  # NO against the market favourite
        ("KXHIGHNY-26NOV18-B66.5", 0.71, 0.90),  # NO against a 30% contender
    ],
)
def test_weather_scan_refuses_to_fade_buckets_the_market_rates(ticker, entry_price, win_probability):
    import asyncio

    from src.jobs.weather_scan import _execute_candidate, _fade_guard_reason

    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"guard should have refused before using {name}")

    candidate = _no_candidate(ticker, entry_price, win_probability)
    assert _fade_guard_reason(candidate)
    opened = asyncio.run(
        _execute_candidate(
            candidate=candidate, market=_event_markets()[0],
            db_manager=Untouchable(), kalshi_client=Untouchable(), live_mode=False,
        )
    )
    assert opened is False


def test_weather_scan_may_still_bet_no_on_a_long_shot_bucket():
    from src.jobs.weather_scan import _fade_guard_reason

    candidate = _no_candidate("KXHIGHNY-26NOV18-B68.5", 0.93, 0.99)
    assert _fade_guard_reason(candidate) is None


def test_fade_guard_without_market_view_falls_back_to_the_entry_price():
    from dataclasses import replace

    from src.jobs.weather_scan import _fade_guard_reason

    base = _weather_candidate(0.60, 0.85)
    # NO at 60c means the market gives the bucket at least 40%: refused.
    assert _fade_guard_reason(replace(base, side="NO")) is not None
    # YES bets are not affected by this guard.
    assert _fade_guard_reason(base) is None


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
