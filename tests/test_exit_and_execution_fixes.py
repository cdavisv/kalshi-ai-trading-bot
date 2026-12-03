"""
Regression tests for the exit / execution bug-fix batch.

Each section pins one confirmed bug:

1.  live tracker exits must sell on the exchange and close from the fill
2.  live profit-taking / stop-loss must never stack sell orders
3.  the legacy trading fallback must persist the position before executing
4.  "closed" without a result is not a resolution; "determined" + result is
5.  stops sit below entry (and the entry bid) and trigger on the bid
6.  paper stops fill at the bid after a gap; a resting TP cannot block a stop
7.  live-trade loop voids the row when execution raises
8.  order POSTs are not blind-retried after an ambiguous failure
9.  the EV gate costs entries at taker fees
10. naive local timestamps are not treated as UTC in the fee-waiver check
11. position-limit enforcement logs paper exits and never "closes" live rows
12. the operator API voids the row when execution fails

Everything runs against fake clients and temp databases.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

import src.clients.kalshi_client as kalshi_client_module
import src.utils.live_enable_preflight as live_enable_preflight
from src.clients.kalshi_client import KalshiAPIError, KalshiClient
from src.config.settings import settings
from src.jobs import execute as execute_module
from src.jobs import track as track_module
from src.jobs import trade as trade_module
from src.jobs.execute import (
    execute_live_position_exit,
    place_profit_taking_orders,
    place_stop_loss_orders,
    reconcile_simulated_exit_orders,
    submit_simulated_sell_limit_order,
)
from src.jobs.track import run_tracking, should_exit_position
from src.utils.database import DatabaseManager, Position
from src.utils.position_limits import PositionLimitsManager, PositionToClose
from src.utils.stop_loss_calculator import StopLossCalculator
from src.utils.trade_pricing import estimate_kalshi_fee, fees_are_waived

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class FakeKalshi:
    """Minimal exchange double: one market, an order blotter, scripted fills."""

    def __init__(self, market, *, fill_fraction=1.0, resting_orders=None):
        self.market = dict(market)
        self.fill_fraction = fill_fraction
        self.resting_orders = list(resting_orders or [])
        self.placed = []
        self.cancelled = []
        self.get_orders_error = None
        self.place_order_error = None

    async def get_market(self, ticker):
        return {"market": dict(self.market)}

    async def get_series(self, ticker):
        return {"series": {}}

    async def get_orderbook(self, ticker, depth=10):
        return {}

    async def get_fills(self, **kwargs):
        return {"fills": []}

    async def get_orders(self, ticker=None, status=None, limit=100, cursor=None):
        if self.get_orders_error is not None:
            raise self.get_orders_error
        return {"orders": [dict(order) for order in self.resting_orders]}

    async def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        self.resting_orders = [o for o in self.resting_orders if o.get("order_id") != order_id]
        return {"order": {"order_id": order_id, "status": "canceled"}}

    async def place_order(self, **kwargs):
        if self.place_order_error is not None:
            raise self.place_order_error
        self.placed.append(kwargs)
        filled = round(float(kwargs["count"]) * self.fill_fraction, 2)
        order = {
            "order_id": f"ord-{len(self.placed)}",
            "client_order_id": kwargs["client_order_id"],
            "action": kwargs["action"],
            "side": kwargs["side"],
            "status": "executed" if filled >= float(kwargs["count"]) else "canceled",
            "fill_count": filled,
        }
        for field in ("yes_price_dollars", "no_price_dollars"):
            if kwargs.get(field) is not None:
                order[field] = kwargs[field]
        # A GTC order that does not fill would rest on the book.
        if kwargs.get("time_in_force") == "good_till_canceled" and filled <= 0:
            order["status"] = "resting"
            self.resting_orders.append(order)
        return {"order": order}

    async def close(self):
        return None


async def _make_db(tmp_path, name="fixes.db") -> DatabaseManager:
    db = DatabaseManager(db_path=str(tmp_path / name))
    await db.initialize()
    return db


async def _add_position(db, **overrides) -> Position:
    fields = dict(
        market_id="FIX-MKT",
        side="YES",
        entry_price=0.50,
        quantity=10,
        timestamp=datetime.now(),
        rationale="fix test",
        confidence=0.85,
        strategy="live_trade",
        stop_loss_price=0.48,
        take_profit_price=0.65,
        max_hold_hours=72,
        entry_fee=0.18,
        contracts_cost=5.0,
        entry_order_id="entry-1",
    )
    fields.update(overrides)
    position = Position(**fields)
    position.id = await db.add_position(position)
    assert position.id is not None
    return position


def _book(bid, ask, **extra):
    market = {
        "status": "active",
        "yes_bid_dollars": f"{bid:.2f}",
        "yes_ask_dollars": f"{ask:.2f}",
        "no_bid_dollars": f"{1 - ask:.2f}",
        "no_ask_dollars": f"{1 - bid:.2f}",
    }
    market.update(extra)
    return market


async def _run_tracking(db, fake, *, live, monkeypatch):
    monkeypatch.setattr(settings.trading, "live_trading_enabled", live, raising=False)
    with patch.object(track_module, "KalshiClient", lambda: fake), patch.object(
        track_module, "manage_live_quick_flip_positions", AsyncMock(return_value={})
    ), patch.object(
        execute_module, "_live_enable_preflight_allows_order", AsyncMock(return_value=True)
    ):
        await run_tracking(db_manager=db, shadow_mode=False)


# ---------------------------------------------------------------------------
# 1. Live tracker exits place a real sell and close only from the fill
# ---------------------------------------------------------------------------


async def test_live_stop_exit_sends_ioc_reduce_only_sell_and_closes_from_fill(tmp_path, monkeypatch):
    db = await _make_db(tmp_path)
    position = await _add_position(db, live=True)
    fake = FakeKalshi(_book(0.46, 0.48))

    await _run_tracking(db, fake, live=True, monkeypatch=monkeypatch)

    assert len(fake.placed) == 1
    order = fake.placed[0]
    assert order["action"] == "sell"
    assert order["side"] == "yes"
    assert order["count"] == 10
    assert order["time_in_force"] == "immediate_or_cancel"
    assert order["reduce_only"] is True
    assert float(order["yes_price_dollars"]) == pytest.approx(0.46)  # the bid

    assert (await db.get_position_by_id(position.id)).status == "closed"
    logs = await db.get_all_trade_logs()
    assert len(logs) == 1
    assert logs[0].live
    assert logs[0].exit_price == pytest.approx(0.46)
    assert logs[0].quantity == pytest.approx(10)
    exit_fee = estimate_kalshi_fee(0.46, 10, maker=False)
    assert logs[0].pnl == pytest.approx((0.46 - 0.50) * 10 - 0.18 - exit_fee)


async def test_live_stop_exit_leaves_position_open_when_sell_does_not_fill(tmp_path, monkeypatch):
    db = await _make_db(tmp_path)
    position = await _add_position(db, live=True)
    fake = FakeKalshi(_book(0.46, 0.48), fill_fraction=0.0)

    await _run_tracking(db, fake, live=True, monkeypatch=monkeypatch)

    assert len(fake.placed) == 1  # it tried
    assert (await db.get_position_by_id(position.id)).status == "open"
    assert await db.get_all_trade_logs() == []


async def test_live_exit_leaves_position_open_when_order_raises(tmp_path, monkeypatch):
    db = await _make_db(tmp_path)
    position = await _add_position(db, live=True)
    fake = FakeKalshi(_book(0.46, 0.48))
    fake.place_order_error = KalshiAPIError("HTTP 400: rejected")

    await _run_tracking(db, fake, live=True, monkeypatch=monkeypatch)

    assert (await db.get_position_by_id(position.id)).status == "open"
    assert await db.get_all_trade_logs() == []


async def test_live_partial_exit_books_filled_quantity_and_keeps_remainder_open(tmp_path):
    db = await _make_db(tmp_path)
    position = await _add_position(db, live=True)
    fake = FakeKalshi(_book(0.46, 0.48), fill_fraction=0.4)

    with patch.object(
        execute_module, "_live_enable_preflight_allows_order", AsyncMock(return_value=True)
    ):
        result = await execute_live_position_exit(
            position=position,
            limit_price=0.46,
            exit_reason="stop_loss",
            db_manager=db,
            kalshi_client=fake,
            shadow_mode=False,
        )

    assert result["filled_quantity"] == pytest.approx(4)
    assert result["positions_closed"] == 0
    stored = await db.get_position_by_id(position.id)
    assert stored.status == "open"
    assert stored.quantity == pytest.approx(6)
    assert stored.contracts_cost == pytest.approx(3.0)
    logs = await db.get_all_trade_logs()
    assert len(logs) == 1
    assert logs[0].quantity == pytest.approx(4)


async def test_live_market_resolution_still_settles_without_an_order(tmp_path, monkeypatch):
    db = await _make_db(tmp_path)
    position = await _add_position(db, live=True)
    fake = FakeKalshi({"status": "finalized", "result": "yes"})

    await _run_tracking(db, fake, live=True, monkeypatch=monkeypatch)

    assert fake.placed == []
    assert (await db.get_position_by_id(position.id)).status == "closed"
    logs = await db.get_all_trade_logs()
    assert len(logs) == 1
    assert logs[0].exit_price == pytest.approx(1.0)
    assert logs[0].exit_fee == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# 2. Live profit-taking / stop-loss never stack sell orders
# ---------------------------------------------------------------------------


async def test_live_profit_taking_never_leaves_stacked_resting_sells(tmp_path):
    db = await _make_db(tmp_path)
    position = await _add_position(db, live=True, take_profit_price=0.90)
    # mid 0.65 = +30%; target 0.65 * 0.98 -> 0.63 is above the 0.60 bid, so
    # the sell cannot fill. Three cycles used to leave three GTC sells of 10.
    fake = FakeKalshi(_book(0.60, 0.70), fill_fraction=0.0)

    with patch.object(
        execute_module, "_live_enable_preflight_allows_order", AsyncMock(return_value=True)
    ):
        for _ in range(3):
            await place_profit_taking_orders(
                db_manager=db,
                kalshi_client=fake,
                profit_threshold=0.20,
                live_mode=True,
                shadow_mode=False,
            )

    assert len(fake.placed) == 3
    assert all(order["time_in_force"] == "immediate_or_cancel" for order in fake.placed)
    assert all(order["reduce_only"] is True for order in fake.placed)
    assert fake.resting_orders == []  # nothing rests, so nothing can stack
    assert (await db.get_position_by_id(position.id)).status == "open"


async def test_live_exit_cancels_an_already_resting_sell_before_selling(tmp_path):
    db = await _make_db(tmp_path)
    position = await _add_position(db, live=True)
    legacy_resting = {
        "order_id": "old-gtc",
        "action": "sell",
        "side": "yes",
        "status": "resting",
        "remaining_count": 10,
        "yes_price_dollars": "0.60",
    }
    unrelated_buy = {"order_id": "a-buy", "action": "buy", "side": "yes", "status": "resting"}
    fake = FakeKalshi(_book(0.40, 0.42), resting_orders=[legacy_resting, unrelated_buy])

    with patch.object(
        execute_module, "_live_enable_preflight_allows_order", AsyncMock(return_value=True)
    ):
        results = await place_stop_loss_orders(
            db_manager=db,
            kalshi_client=fake,
            stop_loss_threshold=-0.15,
            live_mode=True,
            shadow_mode=False,
        )

    assert fake.cancelled == ["old-gtc"]  # the buy is left alone
    assert len(fake.placed) == 1
    assert fake.placed[0]["count"] == 10
    assert results["positions_closed"] == 1
    assert (await db.get_position_by_id(position.id)).status == "closed"


async def test_live_exit_fails_closed_when_resting_orders_cannot_be_checked(tmp_path):
    db = await _make_db(tmp_path)
    position = await _add_position(db, live=True)
    fake = FakeKalshi(_book(0.40, 0.42))
    fake.get_orders_error = RuntimeError("orders endpoint down")

    with patch.object(
        execute_module, "_live_enable_preflight_allows_order", AsyncMock(return_value=True)
    ):
        result = await execute_live_position_exit(
            position=position,
            limit_price=0.40,
            exit_reason="stop_loss",
            db_manager=db,
            kalshi_client=fake,
            shadow_mode=False,
        )

    assert result["success"] is False
    assert fake.placed == []
    assert (await db.get_position_by_id(position.id)).status == "open"


# ---------------------------------------------------------------------------
# 3. Legacy fallback persists the position before executing
# ---------------------------------------------------------------------------


async def _run_legacy_fallback(db, *, execute_result):
    unsaved = Position(
        market_id="LEGACY-1",
        side="YES",
        entry_price=0.50,
        quantity=10,
        timestamp=datetime.now(),
        strategy="directional_trading",
    )
    seen = {}

    async def fake_execute_position(*, position, **_kwargs):
        seen["position_id"] = position.id
        if isinstance(execute_result, Exception):
            raise execute_result
        return execute_result

    db.get_eligible_markets = AsyncMock(return_value=[SimpleNamespace(market_id="LEGACY-1")])
    with patch.object(trade_module, "DatabaseManager", lambda: db), patch.object(
        trade_module, "KalshiClient", lambda: AsyncMock()
    ), patch.object(trade_module, "ModelRouter", lambda **_kw: AsyncMock()), patch.object(
        trade_module, "make_decision_for_market", AsyncMock(return_value=unsaved)
    ), patch.object(trade_module, "execute_position", fake_execute_position):
        results = await trade_module._fallback_legacy_trading(shadow_mode=False)
    return results, seen


async def test_legacy_fallback_saves_position_before_execution(tmp_path):
    db = await _make_db(tmp_path)

    results, seen = await _run_legacy_fallback(db, execute_result=True)

    assert seen["position_id"] is not None
    stored = await db.get_position_by_id(seen["position_id"])
    assert stored is not None and stored.status == "open"
    assert results.total_positions == 1


@pytest.mark.parametrize("execute_result", [False, RuntimeError("boom")])
async def test_legacy_fallback_voids_position_when_execution_fails(tmp_path, execute_result):
    db = await _make_db(tmp_path)

    results, seen = await _run_legacy_fallback(db, execute_result=execute_result)

    stored = await db.get_position_by_id(seen["position_id"])
    assert stored.status == "voided"
    assert results.total_positions == 0


# ---------------------------------------------------------------------------
# 4. Resolution requires a YES/NO result
# ---------------------------------------------------------------------------


def _plain_position(**overrides):
    fields = dict(
        market_id="RES-1",
        side="YES",
        entry_price=0.50,
        quantity=10,
        timestamp=datetime.now(),
        stop_loss_price=0.45,
        take_profit_price=0.65,
        max_hold_hours=72,
    )
    fields.update(overrides)
    return Position(**fields)


@pytest.mark.parametrize("status", ["closed", "determined", "settled", "finalized"])
async def test_resolved_status_without_result_keeps_position_open(status):
    should_exit, reason, _ = await should_exit_position(_plain_position(), 0.55, 0.45, status, "")
    assert (should_exit, reason) == (False, "")


@pytest.mark.parametrize("status", ["closed", "determined", "settled", "finalized"])
async def test_resolved_status_with_result_settles_at_zero_or_one(status):
    lost = await should_exit_position(_plain_position(), 0.30, 0.70, status, "no")
    assert lost == (True, "market_resolution", 0.0)
    won = await should_exit_position(_plain_position(side="NO"), 0.30, 0.70, status, "NO")
    assert won == (True, "market_resolution", 1.0)


async def test_non_binary_result_is_not_booked_as_a_resolution():
    should_exit, _, _ = await should_exit_position(_plain_position(), 0.55, 0.45, "finalized", "void")
    assert should_exit is False


async def test_paper_reconciliation_waits_for_a_result_before_settling(tmp_path):
    db = await _make_db(tmp_path)
    position = await _add_position(db)
    fake = FakeKalshi(_book(0.59, 0.65))
    await submit_simulated_sell_limit_order(
        position=position, limit_price=0.62, db_manager=db, kalshi_client=fake
    )

    fake.market = {"status": "closed", "result": "", "yes_bid_dollars": "0.59"}
    results = await reconcile_simulated_exit_orders(db_manager=db, kalshi_client=fake)
    assert results["positions_closed"] == 0
    assert (await db.get_position_by_id(position.id)).status == "open"
    assert await db.get_all_trade_logs() == []

    fake.market = {"status": "determined", "result": "no"}
    results = await reconcile_simulated_exit_orders(db_manager=db, kalshi_client=fake)
    assert results["positions_closed"] == 1
    logs = await db.get_all_trade_logs()
    assert logs[0].exit_price == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# 5. Stops sit below entry and trigger on the bid
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entry,confidence",
    [(0.10, 0.85), (0.08, 0.70), (0.02, 0.85), (0.50, 0.85), (0.30, 0.70), (0.99, 0.5)],
)
async def test_stop_is_at_least_one_tick_below_entry(entry, confidence):
    levels = StopLossCalculator.calculate_stop_loss_levels(
        entry_price=entry, side="YES", confidence=confidence, market_volatility=0.05
    )
    assert levels["stop_loss_price"] <= round(entry - 0.01, 2) + 1e-9
    assert levels["stop_loss_price"] >= 0.01
    simple = StopLossCalculator.calculate_simple_stop_loss(entry, "YES", stop_loss_pct=0.05)
    assert 0.01 <= simple <= round(entry - 0.01, 2) + 1e-9


async def test_stop_never_goes_below_one_cent():
    levels = StopLossCalculator.calculate_stop_loss_levels(entry_price=0.01, side="YES")
    assert levels["stop_loss_price"] == pytest.approx(0.01)
    # A stop sitting on the entry can never fire: it needs a price below entry.
    assert not StopLossCalculator.is_stop_loss_triggered("YES", 0.01, 0.01, 0.01)


async def test_stop_sits_below_the_entry_bid_when_known():
    levels = StopLossCalculator.calculate_stop_loss_levels(
        entry_price=0.50, side="YES", confidence=0.85, market_volatility=0.05, entry_bid=0.46
    )
    assert levels["stop_loss_price"] == pytest.approx(0.45)


async def test_no_stop_on_first_pass_without_an_adverse_move():
    # Cheap contract bought at the 0.10 ask with a 0.09 bid.
    levels = StopLossCalculator.calculate_stop_loss_levels(
        entry_price=0.10, side="YES", confidence=0.85, market_volatility=0.05, entry_bid=0.09
    )
    cheap = _plain_position(
        entry_price=0.10,
        stop_loss_price=levels["stop_loss_price"],
        take_profit_price=levels["take_profit_price"],
    )
    should_exit, _, _ = await should_exit_position(
        cheap, 0.095, 0.905, "active", "", current_yes_bid=0.09, current_no_bid=0.90
    )
    assert should_exit is False

    # 0.50 entry at the ask of a 0.46/0.50 book: mid 0.48 used to hit the stop.
    levels = StopLossCalculator.calculate_stop_loss_levels(
        entry_price=0.50, side="YES", confidence=0.85, market_volatility=0.05, entry_bid=0.46
    )
    wide = _plain_position(
        stop_loss_price=levels["stop_loss_price"], take_profit_price=levels["take_profit_price"]
    )
    should_exit, _, _ = await should_exit_position(
        wide, 0.48, 0.52, "active", "", current_yes_bid=0.46, current_no_bid=0.50
    )
    assert should_exit is False


async def test_stop_triggers_when_the_bid_falls_through_it():
    position = _plain_position(stop_loss_price=0.45)
    # Mid 0.47 is still above the stop, but the sellable price (bid) is not.
    should_exit, reason, exit_price = await should_exit_position(
        position, 0.47, 0.53, "active", "", current_yes_bid=0.44, current_no_bid=0.50
    )
    assert should_exit and reason.startswith("stop_loss_triggered")
    assert exit_price == pytest.approx(0.44)

    # Bid still above the stop: no trigger even though the mid moved down.
    should_exit, _, _ = await should_exit_position(
        _plain_position(stop_loss_price=0.45), 0.47, 0.53, "active", "",
        current_yes_bid=0.46, current_no_bid=0.52,
    )
    assert should_exit is False


async def test_legacy_stop_stored_on_the_entry_is_pulled_one_tick_below():
    position = _plain_position(entry_price=0.10, stop_loss_price=0.10, take_profit_price=0.13)
    should_exit, _, _ = await should_exit_position(
        position, 0.10, 0.90, "active", "", current_yes_bid=0.10, current_no_bid=0.89
    )
    assert should_exit is False
    assert position.stop_loss_price == pytest.approx(0.09)


async def test_filled_entry_keeps_its_stop_below_the_entry_bid():
    position = _plain_position(stop_loss_price=0.48)
    execute_module._keep_stop_below_entry_bid(
        position=position, fill_price=0.50, market_info=_book(0.46, 0.50)
    )
    assert position.stop_loss_price == pytest.approx(0.45)


async def test_stop_decision_is_identical_for_paper_and_live_positions():
    for bid in (0.44, 0.46):
        outcomes = []
        for live in (False, True):
            outcomes.append(
                await should_exit_position(
                    _plain_position(stop_loss_price=0.45, live=live),
                    0.47, 0.53, "active", "", current_yes_bid=bid, current_no_bid=0.50,
                )
            )
        assert outcomes[0] == outcomes[1]


# ---------------------------------------------------------------------------
# 6. Paper stops after a gap, and a resting TP order blocking a stop
# ---------------------------------------------------------------------------


async def test_paper_stop_fills_at_the_bid_after_a_gap_down(tmp_path, monkeypatch):
    db = await _make_db(tmp_path)
    position = await _add_position(db)
    fake = FakeKalshi(_book(0.29, 0.31))  # gapped far below the 0.41 stop level

    await _run_tracking(db, fake, live=False, monkeypatch=monkeypatch)

    assert (await db.get_position_by_id(position.id)).status == "closed"
    assert await db.get_simulated_orders(action="sell", status="resting") == []
    logs = await db.get_all_trade_logs()
    assert len(logs) == 1
    assert logs[0].exit_price == pytest.approx(0.29)
    assert logs[0].exit_fee == pytest.approx(estimate_kalshi_fee(0.29, 10, maker=False))
    assert fake.placed == []  # paper mode never touches the exchange


async def test_paper_stop_cancels_a_resting_take_profit_and_exits(tmp_path, monkeypatch):
    db = await _make_db(tmp_path)
    position = await _add_position(db, take_profit_price=0.70)
    fake = FakeKalshi(_book(0.59, 0.65))

    # Rally: a profit-taking limit rests above the bid.
    await _run_tracking(db, fake, live=False, monkeypatch=monkeypatch)
    assert len(await db.get_simulated_orders(action="sell", status="resting")) == 1
    assert (await db.get_position_by_id(position.id)).status == "open"

    # Reversal through the 0.48 stop while that order is still resting.
    fake.market = _book(0.45, 0.47)
    await _run_tracking(db, fake, live=False, monkeypatch=monkeypatch)

    assert (await db.get_position_by_id(position.id)).status == "closed"
    assert await db.get_simulated_orders(action="sell", status="resting") == []
    logs = await db.get_all_trade_logs()
    assert len(logs) == 1
    assert logs[0].exit_price == pytest.approx(0.45)


# ---------------------------------------------------------------------------
# 7 + 9. Live-trade loop: void on any execution exception; taker-fee gate
# ---------------------------------------------------------------------------


async def _run_live_trade_loop(monkeypatch, *, live, execute_fn, db_name):
    """Drive one LiveTradeDecisionLoop cycle with a below-ask limit (0.44 vs 0.45 ask)."""
    import json

    from tests import test_live_trade_job as loop_fixtures

    monkeypatch.setattr(settings.trading, "live_trading_enabled", live, raising=False)
    monkeypatch.setattr(settings.trading, "shadow_mode_enabled", False, raising=False)
    monkeypatch.setattr(settings.trading, "daily_ai_budget", 10.0, raising=False)
    monkeypatch.setattr(settings.trading, "max_position_size_pct", 3.0, raising=False)
    monkeypatch.setattr(settings.trading, "live_trade_min_net_edge", 0.0, raising=False)

    db = await loop_fixtures._build_test_db_manager(db_name)
    market = {
        "ticker": "KXFIX-EVT-M1",
        "title": "Team H moneyline",
        "yes_midpoint": 0.44,
        "yes_bid": 0.43,
        "yes_ask": 0.45,
        "no_bid": 0.55,
        "no_ask": 0.57,
        "yes_spread": 0.02,
        "volume": 3600,
        "volume_24h": 3600.0,
        "expiration_ts": 4102444800,
        "hours_to_expiry": 2.0,
    }
    event = {
        "event_ticker": "KXFIX-EVT",
        "title": "Will Team H win live?",
        "category": "Sports",
        "focus_type": "sports",
        "hours_to_expiry": 2.0,
        "live_score": 74.0,
        "is_live_candidate": True,
        "volume_24h": 6200.0,
        "avg_yes_spread": 0.02,
        "markets": [market],
    }
    scout = json.dumps(
        {
            "summary": "One live sports event is worth deeper work.",
            "selected_events": [{"event_ticker": "KXFIX-EVT", "priority": 1, "reason": "Tight spread."}],
        }
    )
    specialist = json.dumps(
        {
            "summary": "Sports specialist likes the live YES side.",
            "action": "TRADE",
            "market_ticker": "KXFIX-EVT-M1",
            "side": "YES",
            "confidence": 0.77,
            "edge_pct": 0.10,
            "position_size_pct": 2.0,
            "hold_minutes": 45,
            "limit_price": 0.44,
            "execution_style": "LIVE_TRADE",
            "risk_flags": [],
            "reasoning": "Liquid enough for the standard executor.",
        }
    )

    async def allow(**_kwargs):
        return True, None

    loop = loop_fixtures.LiveTradeDecisionLoop(
        db_manager=db,
        kalshi_client=loop_fixtures.FakeKalshiClient(),
        model_router=loop_fixtures.FakeModelRouter(
            [
                scout,
                specialist,
                *loop_fixtures._debate_response_bundle(
                    trader_limit_price=44,
                    trader_confidence=0.78,
                    trader_reasoning="Debate confirms the execution path.",
                ),
            ]
        ),
        research_service=loop_fixtures.FakeResearchService([event]),
        execute_position_fn=execute_fn,
        guardrail_fn=allow,
    )
    summary = await loop.run_once()
    await loop.close()
    execution_rows = await db.list_live_trade_decisions(limit=5, step="execution")
    return db, summary, execution_rows


@pytest.mark.parametrize("live", [False, True])
async def test_live_trade_gate_costs_a_below_ask_limit_at_taker_fees(monkeypatch, live):
    import json

    async def execute_ok(**_kwargs):
        return True

    _db, summary, execution_rows = await _run_live_trade_loop(
        monkeypatch, live=live, execute_fn=execute_ok, db_name=f"fix_gate_taker_{int(live)}"
    )

    assert summary.executed_positions == 1
    gate = json.loads(execution_rows[0]["payload_json"])["gate_snapshot"]
    assert gate["expects_maker_entry"] is False
    taker_fee = 0.07 * 0.44 * 0.56
    maker_fee = 0.0175 * 0.44 * 0.56
    # Per-contract fee is the taker fee (cent rounding only ever rounds up).
    assert gate["fees_per_contract"] >= taker_fee - 1e-9
    assert gate["fees_per_contract"] > maker_fee * 2


@pytest.mark.parametrize("live", [False, True])
async def test_live_trade_loop_voids_the_row_when_execution_raises(monkeypatch, live):
    seen = {}

    async def execute_raises(**kwargs):
        seen["position_id"] = kwargs["position"].id
        raise RuntimeError("unexpected executor failure")

    db, summary, execution_rows = await _run_live_trade_loop(
        monkeypatch, live=live, execute_fn=execute_raises, db_name=f"fix_exec_raises_{int(live)}"
    )

    assert summary.executed_positions == 0
    assert (await db.get_position_by_id(seen["position_id"])).status == "voided"
    assert await db.get_open_positions() == []
    assert execution_rows[0]["status"] == "error"
    assert execution_rows[0]["error"] == "execution_exception"


async def test_live_trade_loop_keeps_the_row_when_a_fill_preceded_the_exception(monkeypatch):
    seen = {}

    async def execute_fills_then_raises(**kwargs):
        position = kwargs["position"]
        seen["position_id"] = position.id
        position.entry_order_id = "kalshi-order-1"  # stamped by execute_position on fill
        raise RuntimeError("bookkeeping failed after the fill")

    db, summary, _rows = await _run_live_trade_loop(
        monkeypatch, live=True, execute_fn=execute_fills_then_raises, db_name="fix_exec_filled_raises"
    )

    assert summary.executed_positions == 0
    # Contracts are held on the exchange: the row must stay visible to the tracker.
    assert (await db.get_position_by_id(seen["position_id"])).status == "open"


# ---------------------------------------------------------------------------
# 8. Order placement is not blind-retried
# ---------------------------------------------------------------------------


class _ScriptedHttpClient:
    """httpx.AsyncClient stand-in that replays scripted outcomes per request."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    async def request(self, method, url, headers=None, content=None):
        self.requests.append((method, url))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        status_code, payload = outcome
        return httpx.Response(status_code, json=payload, request=httpx.Request(method, url))

    async def aclose(self):
        return None


@pytest.fixture
def order_client(monkeypatch):
    monkeypatch.setattr(KalshiClient, "_load_private_key", lambda self: None)
    monkeypatch.setattr(KalshiClient, "_sign_request", lambda self, *a, **k: "sig")
    monkeypatch.setattr(kalshi_client_module.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(
        live_enable_preflight, "ensure_live_enable_preflight_passes", AsyncMock(return_value=None)
    )
    client = KalshiClient(api_key="test-key", base_url="https://demo-api.kalshi.co")
    client.private_key = object()
    client._private_key_loaded = True

    def install(outcomes):
        client.client = _ScriptedHttpClient(outcomes)
        return client.client

    client.install = install
    return client


async def _place(client):
    return await client.place_order(
        ticker="T-1",
        client_order_id="coid-1",
        side="yes",
        action="buy",
        count=5,
        yes_price_dollars="0.50",
        time_in_force="fill_or_kill",
    )


async def test_order_timeout_returns_the_accepted_order_instead_of_resubmitting(order_client):
    http = order_client.install(
        [
            httpx.ReadTimeout("timed out"),
            (200, {"orders": [{"order_id": "o-9", "client_order_id": "coid-1", "status": "executed"}]}),
        ]
    )

    response = await _place(order_client)

    assert response["order"]["order_id"] == "o-9"
    assert [method for method, _ in http.requests] == ["POST", "GET"]  # exactly one POST


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("timed out"), (503, {"error": "unavailable"})])
async def test_ambiguous_order_failure_raises_once_when_no_order_exists(order_client, failure):
    http = order_client.install([failure, (200, {"orders": []})])

    with pytest.raises(KalshiAPIError):
        await _place(order_client)

    assert [method for method, _ in http.requests].count("POST") == 1


async def test_order_post_still_retries_when_the_request_never_left(order_client):
    http = order_client.install(
        [
            httpx.ConnectError("connection refused"),
            (429, {"error": "rate limited"}),
            (200, {"order": {"order_id": "o-1", "status": "executed"}}),
        ]
    )

    response = await _place(order_client)

    assert response["order"]["order_id"] == "o-1"
    assert [method for method, _ in http.requests] == ["POST", "POST", "POST"]


async def test_idempotent_reads_keep_retrying_transport_errors(order_client):
    http = order_client.install([httpx.ReadTimeout("timed out"), (200, {"market": {"ticker": "T-1"}})])

    response = await order_client.get_market("T-1")

    assert response["market"]["ticker"] == "T-1"
    assert len(http.requests) == 2


# ---------------------------------------------------------------------------
# 10. Fee waiver: naive timestamps are local time, not UTC
# ---------------------------------------------------------------------------


async def test_fee_waiver_treats_naive_timestamps_as_local_time():
    expired = datetime.now(timezone.utc) - timedelta(minutes=5)
    active = datetime.now(timezone.utc) + timedelta(minutes=5)

    # datetime.now() (naive, local) must agree with the aware "now" whatever
    # the machine's UTC offset is.
    assert fees_are_waived(expired.isoformat(), trade_ts=datetime.now()) is False
    assert fees_are_waived(active.isoformat(), trade_ts=datetime.now()) is True
    assert fees_are_waived(expired.isoformat(), trade_ts=datetime.now(timezone.utc)) is False
    assert fees_are_waived(active.isoformat(), trade_ts=datetime.now(timezone.utc)) is True


async def test_fee_waiver_accepts_offsetless_api_timestamps():
    active = (datetime.now(timezone.utc) + timedelta(hours=1)).replace(tzinfo=None)
    assert fees_are_waived(active.isoformat(), trade_ts=datetime.now(timezone.utc)) is True


# ---------------------------------------------------------------------------
# 11. Position-limit enforcement
# ---------------------------------------------------------------------------


def _candidate(position):
    return PositionToClose(
        position_id=position.id,
        market_id=position.market_id,
        side=position.side,
        current_pnl=0.0,
        confidence=0.5,
        age_hours=1.0,
        priority_score=1.0,
    )


async def test_position_limit_enforcement_logs_a_paper_exit(tmp_path):
    db = await _make_db(tmp_path)
    position = await _add_position(db)
    manager = PositionLimitsManager(db, FakeKalshi(_book(0.47, 0.49)))

    assert await manager._close_position(_candidate(position)) is True

    assert (await db.get_position_by_id(position.id)).status == "closed"
    logs = await db.get_all_trade_logs()
    assert len(logs) == 1
    assert logs[0].exit_price == pytest.approx(0.47)
    exit_fee = estimate_kalshi_fee(0.47, 10, maker=False)
    assert logs[0].pnl == pytest.approx((0.47 - 0.50) * 10 - 0.18 - exit_fee)


async def test_position_limit_enforcement_never_closes_a_live_row(tmp_path):
    db = await _make_db(tmp_path)
    position = await _add_position(db, live=True)
    fake = FakeKalshi(_book(0.47, 0.49))
    manager = PositionLimitsManager(db, fake)
    manager.max_positions = 0

    result = await manager.enforce_position_limits()

    assert result["positions_closed"] == 0
    assert (await db.get_position_by_id(position.id)).status == "open"
    assert await db.get_all_trade_logs() == []
    assert fake.placed == []


async def test_position_limit_enforcement_keeps_paper_row_open_without_a_bid(tmp_path):
    db = await _make_db(tmp_path)
    position = await _add_position(db)
    manager = PositionLimitsManager(db, FakeKalshi({"status": "active"}))

    assert await manager._close_position(_candidate(position)) is False
    assert (await db.get_position_by_id(position.id)).status == "open"


# ---------------------------------------------------------------------------
# 12. Operator API voids the row when execution fails
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("executed", [True, False])
async def test_operator_place_order_voids_position_only_on_failure(tmp_path, executed):
    from src import operator_api

    db = await _make_db(tmp_path)
    with patch.object(operator_api, "execute_position", AsyncMock(return_value=executed)):
        result = await operator_api._execute_tool(
            "place_order",
            {"ticker": "OP-1", "side": "YES", "limit_price": 0.5, "quantity": 3},
            client=FakeKalshi(_book(0.49, 0.50)),
            db=db,
        )

    assert result["executed"] is executed
    stored = await db.get_position_by_id(result["position_id"])
    assert stored.status == ("open" if executed else "voided")


async def test_operator_place_order_voids_position_when_execution_raises(tmp_path):
    from src import operator_api

    db = await _make_db(tmp_path)
    with patch.object(
        operator_api, "execute_position", AsyncMock(side_effect=RuntimeError("boom"))
    ), pytest.raises(RuntimeError):
        await operator_api._execute_tool(
            "place_order",
            {"ticker": "OP-2", "side": "YES", "limit_price": 0.5, "quantity": 3},
            client=FakeKalshi(_book(0.49, 0.50)),
            db=db,
        )

    positions = await db.get_open_positions()
    assert positions == []
