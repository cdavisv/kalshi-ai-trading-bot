"""
Regression tests for the strategy-layer honesty fixes:

  1. no phantom open positions when an entry cannot fill (enter at the ask, void on failure)
  2. closed-but-unsettled markets are not booked at a made-up price
  3. quick-flip stops sit below the entry-time bid (no same-cycle stop-outs)
  4. quick-flip EV gate prices what execution does + max-hold exit at the bid
  5. enforcer daily-loss / hourly windows honor naive-local timestamps
  6. market-prior snapshot sampling converts local-naive timestamps correctly
  7. market making never quotes a bid through the ask; dollar sizing; taker fills
  8. portfolio optimizer: per-side Kelly, Kelly-capped allocations, single-opportunity guard
  9. outcome meta-model: a failed honesty guard does not resurrect the stale model
 10. safe compounder: probability from the live book, cash decremented per order
 11. weather scan: exposure map + strategy tag, size down to the enforcer cap

All tests use fake clients and temp databases; nothing touches the network.
"""

from __future__ import annotations

import contextlib
import io
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from src.config.settings import settings
from src.utils.database import (
    DatabaseManager,
    Market,
    Position,
    SimulatedOrder,
    TradeLog,
)
from src.utils.trade_pricing import estimate_kalshi_fee


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _market_payload(yes_bid, yes_ask, last, *, ticker="T", status="active", result=""):
    return {
        "market": {
            "ticker": ticker,
            "status": status,
            "result": result,
            "title": "t",
            "yes_bid_dollars": f"{yes_bid:.4f}",
            "yes_ask_dollars": f"{yes_ask:.4f}",
            "no_bid_dollars": f"{1 - yes_ask:.4f}" if yes_ask else "0",
            "no_ask_dollars": f"{1 - yes_bid:.4f}" if yes_bid else "0",
            "last_price_dollars": f"{last:.4f}",
            "volume": 5000,
            "fee_type": "quadratic",
            "yes_ask_size_fp": "1000",
            "no_ask_size_fp": "1000",
        }
    }


class FakeKalshi:
    """Read-only fake exchange client. Never places an order."""

    def __init__(self, market, *, balance_cents=100000):
        self.market = market
        self.balance_cents = balance_cents

    async def get_market(self, ticker):
        return self.market

    async def get_series(self, *args, **kwargs):
        return {}

    async def get_market_trades(self, *args, **kwargs):
        return {"trades": []}

    async def get_balance(self):
        return {"balance": self.balance_cents, "portfolio_value": 0}

    async def get_positions(self, *args, **kwargs):
        return {"market_positions": [], "event_positions": []}

    async def get_orders(self, *args, **kwargs):
        return {"orders": []}

    async def get_orderbook(self, *args, **kwargs):
        # No depth available: the paper executor falls back to the top-of-book
        # ask from the market quote, which is what these tests assert against.
        raise RuntimeError("fake client exposes no orderbook depth")

    async def place_order(self, *args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("tests must never place an order")


async def _new_db(tmp_path, name="t.db") -> DatabaseManager:
    db = DatabaseManager(db_path=str(tmp_path / name))
    await db.initialize()
    return db


@pytest.fixture
def paper_mode():
    previous = settings.trading.live_trading_enabled
    settings.trading.live_trading_enabled = False
    try:
        yield
    finally:
        settings.trading.live_trading_enabled = previous


def _position_rows(db: DatabaseManager):
    con = sqlite3.connect(db.db_path)
    try:
        return con.execute(
            "SELECT market_id, side, entry_price, quantity, status, entry_order_id FROM positions"
        ).fetchall()
    finally:
        con.close()


def _quick_flip(db=None, client=None, **config):
    from src.strategies.quick_flip_scalping import QuickFlipConfig, QuickFlipScalpingStrategy

    return QuickFlipScalpingStrategy(
        db_manager=db if db is not None else object(),
        kalshi_client=client if client is not None else object(),
        xai_client=object(),
        config=QuickFlipConfig(**config),
    )


def _qf_position(*, entry=0.10, stop=0.05, target=0.12, opened_at=None, live=False):
    return Position(
        market_id="T",
        side="YES",
        entry_price=entry,
        quantity=100,
        timestamp=opened_at or datetime.now(),
        rationale="QF",
        strategy="quick_flip_scalping",
        entry_fee=estimate_kalshi_fee(entry, 100, maker=False),
        contracts_cost=entry * 100,
        entry_order_id="sim",
        stop_loss_price=stop,
        take_profit_price=target,
        live=live,
    )


def _opportunity(market_id, predicted, market_prob, confidence=0.7, days=10.0):
    from src.strategies.portfolio_optimization import MarketOpportunity

    edge = predicted - market_prob
    opp = MarketOpportunity(
        market_id=market_id,
        market_title=market_id,
        predicted_probability=predicted,
        market_probability=market_prob,
        confidence=confidence,
        edge=edge,
        volatility=(market_prob * (1 - market_prob)) ** 0.5,
        expected_return=abs(edge) * confidence,
        max_loss=market_prob if edge > 0 else 1 - market_prob,
        time_to_expiry=days,
        correlation_score=0.0,
        kelly_fraction=0.0,
        fractional_kelly=0.0,
        risk_adjusted_fraction=0.0,
        sharpe_ratio=0.0,
        sortino_ratio=0.0,
        max_drawdown_contribution=0.0,
    )
    opp.edge_percentage = edge
    opp.recommended_side = "YES" if edge > 0 else "NO"
    return opp


# ---------------------------------------------------------------------------
# 1. Phantom positions
# ---------------------------------------------------------------------------


async def test_immediate_trade_enters_at_executable_ask_not_mid(tmp_path, paper_mode):
    from src.strategies import portfolio_optimization as po

    db = await _new_db(tmp_path)
    # 4c spread: the mid (0.42) can never fill against the 0.44 ask.
    fake = FakeKalshi(_market_payload(0.40, 0.44, 0.42))

    await po._evaluate_immediate_trade(_opportunity("T", 0.62, 0.42, 0.8, 5.0), db, fake, 1000.0)

    rows = _position_rows(db)
    assert len(rows) == 1
    _market, side, entry_price, quantity, status, entry_order_id = rows[0]
    assert side == "YES"
    assert status == "open"
    assert entry_price == pytest.approx(0.44)
    assert quantity >= 1
    # A filled paper entry carries its simulated order id; a phantom row does not.
    assert entry_order_id


async def test_immediate_trade_voids_position_when_execution_fails(tmp_path, paper_mode, monkeypatch):
    from src.jobs import execute as execute_module
    from src.strategies import portfolio_optimization as po

    db = await _new_db(tmp_path)
    fake = FakeKalshi(_market_payload(0.40, 0.44, 0.42))
    monkeypatch.setattr(execute_module, "execute_position", AsyncMock(return_value=False))

    await po._evaluate_immediate_trade(_opportunity("T", 0.62, 0.42, 0.8, 5.0), db, fake, 1000.0)

    rows = _position_rows(db)
    assert len(rows) == 1
    assert rows[0][4] == "voided"
    assert await db.get_open_positions() == []


async def _unified_system(db, fake):
    from src.strategies.unified_trading_system import UnifiedAdvancedTradingSystem

    system = UnifiedAdvancedTradingSystem(db, fake, None)
    system.total_capital = 1000.0
    system.directional_capital = 700.0
    return system


def _allocation(fractions):
    from src.strategies.portfolio_optimization import PortfolioAllocation

    return PortfolioAllocation(
        allocations=fractions,
        total_capital_used=0.0,
        expected_portfolio_return=0.0,
        portfolio_volatility=0.0,
        portfolio_sharpe=0.0,
        max_portfolio_drawdown=0.0,
        diversification_ratio=0.0,
        portfolio_var_95=0.0,
        portfolio_cvar_95=0.0,
        aggregate_kelly_fraction=0.0,
        portfolio_growth_rate=0.0,
    )


async def test_unified_allocation_uses_ask_and_voids_failed_entries(tmp_path, paper_mode, monkeypatch):
    from src.jobs import execute as execute_module

    ticker = "KXNCAAB-26NOV18-AAA"
    db = await _new_db(tmp_path)
    fake = FakeKalshi(_market_payload(0.40, 0.44, 0.42, ticker=ticker))
    system = await _unified_system(db, fake)
    seen = {}

    async def _refuse(position, live_mode, db_manager, kalshi_client, **kwargs):
        seen["limit"] = position.entry_price
        return False

    monkeypatch.setattr(execute_module, "execute_position", _refuse)

    results = await system._execute_portfolio_allocations(
        _allocation({ticker: 0.02}), [_opportunity(ticker, 0.62, 0.42, 0.8, 5.0)]
    )

    # The entry limit handed to the executor is the YES ask, not the 0.42 mid.
    assert seen["limit"] == pytest.approx(0.44)
    assert results["failed_executions"] == 1
    rows = _position_rows(db)
    assert len(rows) == 1 and rows[0][4] == "voided"
    assert await db.get_open_positions() == []


# ---------------------------------------------------------------------------
# 2. Closed-but-unsettled markets
# ---------------------------------------------------------------------------


async def test_quick_flip_leaves_closed_unsettled_position_open_then_settles(tmp_path, paper_mode):
    db = await _new_db(tmp_path)
    position = _qf_position()
    position.id = await db.add_position(position)

    # Closed, no result yet, empty book, a stale last trade above the entry.
    fake = FakeKalshi(_market_payload(0.0, 0.0, 0.14, status="closed", result=""))
    strategy = _quick_flip(db, fake)
    results = await strategy.manage_live_positions()

    assert results["positions_closed"] == 0
    assert await db.get_all_trade_logs() == []
    assert len(await db.get_open_non_live_positions()) == 1

    # Once the exchange publishes the result the held side settles at 1.00 / 0.00.
    fake.market = _market_payload(0.0, 0.0, 0.14, status="finalized", result="no")
    results = await strategy.manage_live_positions()

    assert results["positions_closed"] == 1
    logs = await db.get_all_trade_logs()
    assert len(logs) == 1
    assert logs[0].exit_price == pytest.approx(0.0)
    assert logs[0].pnl < 0
    assert await db.get_open_non_live_positions() == []


async def test_market_making_settlement_price_requires_a_result():
    from src.strategies.market_making import AdvancedMarketMaker

    closed_no_result = {"status": "closed", "result": "", "yes_bid_dollars": "0.3000"}
    assert AdvancedMarketMaker._market_settlement_exit_price(closed_no_result, "YES") is None
    assert AdvancedMarketMaker._market_settlement_exit_price({"result": "yes"}, "YES") == 1.0
    assert AdvancedMarketMaker._market_settlement_exit_price({"result": "yes"}, "NO") == 0.0
    assert AdvancedMarketMaker._market_settlement_exit_price({"result": "no"}, "NO") == 1.0


async def test_market_making_leaves_closed_unsettled_position_open(tmp_path, paper_mode):
    from src.strategies.market_making import AdvancedMarketMaker

    db = await _new_db(tmp_path)
    position_id = await db.add_position(
        Position(
            market_id="T",
            side="YES",
            entry_price=0.50,
            quantity=10,
            timestamp=datetime.now(),
            rationale="mm",
            live=False,
            strategy="market_making",
        )
    )
    await db.add_simulated_order(
        SimulatedOrder(
            strategy="market_making",
            market_id="T",
            side="YES",
            action="sell",
            price=0.55,
            quantity=10,
            status="resting",
            live=False,
            order_id="sim_exit",
            placed_at=datetime.now(),
            position_id=position_id,
        )
    )
    fake = FakeKalshi(_market_payload(0.30, 0.0, 0.30, status="closed", result=""))
    maker = AdvancedMarketMaker(db, fake, object(), capital=100.0)

    results = await maker.reconcile_persisted_paper_orders()
    assert results["exits_filled"] == 0
    assert await db.get_all_trade_logs() == []
    assert await db.get_position_by_market_and_side("T", "YES") is not None

    fake.market = _market_payload(0.0, 0.0, 0.30, status="finalized", result="yes")
    results = await maker.reconcile_persisted_paper_orders()
    assert results["exits_filled"] == 1
    logs = await db.get_all_trade_logs()
    assert len(logs) == 1 and logs[0].exit_price == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# 3. Quick-flip stop placement
# ---------------------------------------------------------------------------


def test_quick_flip_stop_sits_spread_plus_tick_below_entry_bid():
    strategy = _quick_flip()

    # Legacy percentage-only stop: one tick under a low-priced entry.
    assert strategy._calculate_stop_loss_price(entry_price=0.10, tick_size=0.01) == pytest.approx(0.09)

    # Entry at the 0.10 ask against a 0.08 bid (2c spread): stop <= 0.08 - 0.02 - 0.01.
    stop = strategy._calculate_stop_loss_price(entry_price=0.10, tick_size=0.01, current_bid=0.08)
    assert stop == pytest.approx(0.05)

    for ask, bid in ((0.05, 0.04), (0.12, 0.10), (0.15, 0.14), (0.20, 0.17)):
        stop = strategy._calculate_stop_loss_price(entry_price=ask, tick_size=0.01, current_bid=bid)
        assert stop <= max(0.01, bid - (ask - bid) - 0.01) + 1e-9
        assert stop >= 0.01

    # Floor: never below one tick.
    assert strategy._calculate_stop_loss_price(
        entry_price=0.02, tick_size=0.01, current_bid=0.01
    ) == pytest.approx(0.01)


async def test_quick_flip_does_not_stop_out_on_unchanged_entry_quote(tmp_path, paper_mode):
    db = await _new_db(tmp_path)
    fake = FakeKalshi(_market_payload(0.08, 0.10, 0.09))
    strategy = _quick_flip(db, fake)
    strategy._calculate_dynamic_exit_price = AsyncMock(return_value=None)

    stop = strategy._calculate_stop_loss_price(entry_price=0.10, tick_size=0.01, current_bid=0.08)
    position = _qf_position(entry=0.10, stop=stop)
    position.id = await db.add_position(position)

    results = await strategy.manage_live_positions()  # quote identical to entry time

    assert results["losses_cut"] == 0
    assert results["positions_closed"] == 0
    assert await db.get_all_trade_logs() == []


def _qf_gate_inputs():
    market = Market(
        market_id="TEST-MKT",
        title="Test market",
        yes_price=0.18,
        no_price=0.82,
        volume=5000,
        expiration_ts=int((datetime.now() + timedelta(hours=2)).timestamp()),
        category="test",
        status="open",
        last_updated=datetime.now(),
    )
    market_info = {
        "yes_bid_dollars": "0.18",
        "yes_ask_dollars": "0.19",
        "no_bid_dollars": "0.81",
        "no_ask_dollars": "0.82",
        "volume_fp": "5000.00",
    }
    orderbook = {"yes_dollars": [["0.18", "100.00"]], "no_dollars": [["0.81", "100.00"]]}
    return market, market_info, orderbook


def _qf_gate_strategy():
    strategy = _quick_flip(
        capital_per_trade=5.0,
        max_position_size=25,
        confidence_threshold=0.6,
        min_net_profit_per_trade=0.10,
        min_net_roi=0.03,
    )
    strategy._analyze_market_movement = AsyncMock(
        return_value={"target_price": 0.20, "confidence": 0.95, "reason": "small bounce"}
    )
    strategy._get_recent_trade_stats = AsyncMock(
        return_value={
            "trade_count": 10.0,
            "recent_max_price": 0.22,
            "recent_min_price": 0.18,
            "recent_last_price": 0.20,
        }
    )
    return strategy


async def test_quick_flip_opportunity_carries_bid_anchored_stop():
    strategy = _qf_gate_strategy()
    market, market_info, orderbook = _qf_gate_inputs()

    opportunity = await strategy._evaluate_price_opportunity(
        market, market_info, orderbook, "YES", hours_to_expiry=2.0, market_volume=5000
    )

    assert opportunity is not None
    # bid 0.18, ask 0.19 -> stop at most 0.18 - 0.01 (spread) - 0.01 (tick).
    assert opportunity.stop_loss_price == pytest.approx(0.16)
    assert opportunity.stop_loss_price < 0.18


async def test_quick_flip_rejects_entry_already_at_its_stop():
    strategy = _qf_gate_strategy()
    market, market_info, orderbook = _qf_gate_inputs()
    # Force the degenerate case: the computed stop is not below the current bid.
    strategy._calculate_stop_loss_price = lambda **kwargs: 0.18

    opportunity = await strategy._evaluate_price_opportunity(
        market, market_info, orderbook, "YES", hours_to_expiry=2.0, market_volume=5000
    )

    assert opportunity is None
    strategy._analyze_market_movement.assert_not_awaited()


async def test_quick_flip_paper_entry_persists_gate_stop(tmp_path, paper_mode):
    from src.strategies.quick_flip_scalping import QuickFlipOpportunity

    db = await _new_db(tmp_path)
    fake = FakeKalshi(_market_payload(0.08, 0.10, 0.09))
    strategy = _quick_flip(db, fake)
    strategy._passes_portfolio_enforcer = AsyncMock(return_value=True)
    opportunity = QuickFlipOpportunity(
        market_id="T",
        market_title="t",
        side="YES",
        entry_price=0.10,
        exit_price=0.12,
        quantity=10,
        expected_profit=0.1,
        confidence_score=0.9,
        movement_indicator="bounce",
        max_hold_time=30,
        tick_size=0.01,
        stop_loss_price=0.05,
    )

    assert await strategy._execute_single_quick_flip(opportunity, shadow_mode=False) is True

    stored = await db.get_position_by_market_and_side("T", "YES")
    assert stored is not None
    assert stored.stop_loss_price == pytest.approx(0.05)


# ---------------------------------------------------------------------------
# 4. Quick-flip EV gate + max hold
# ---------------------------------------------------------------------------


def test_quick_flip_gate_charges_taker_entry_fee():
    strategy = _quick_flip()
    estimate = strategy._estimate_trade_profit(entry_price=0.18, exit_price=0.23, quantity=25)

    assert estimate["entry_fee"] == pytest.approx(estimate_kalshi_fee(0.18, 25, maker=False))
    assert estimate["exit_fee"] == pytest.approx(estimate_kalshi_fee(0.23, 25, maker=True))

    maker = strategy._estimate_trade_profit(
        entry_price=0.18, exit_price=0.23, quantity=25, entry_maker=True
    )
    assert maker["entry_fee"] == pytest.approx(estimate_kalshi_fee(0.18, 25, maker=True))
    assert maker["net_profit"] > estimate["net_profit"]


def test_quick_flip_required_win_probability_measures_loss_to_the_bid_anchored_stop():
    strategy = _quick_flip()
    entry, bid, quantity, reward = 0.10, 0.08, 100, 1.00

    required = strategy._required_win_probability(
        entry_price=entry,
        quantity=quantity,
        net_profit_at_target=reward,
        tick_size=0.01,
        current_bid=bid,
    )

    stop = strategy._calculate_stop_loss_price(entry_price=entry, tick_size=0.01, current_bid=bid)
    assert stop < bid
    risk = (
        (entry - stop) * quantity
        + estimate_kalshi_fee(entry, quantity, maker=False)
        + estimate_kalshi_fee(stop, quantity, maker=False)
    )
    assert required == pytest.approx(risk / (risk + reward))

    # The old gate (percentage stop one tick under the entry) understated the risk.
    optimistic = strategy._required_win_probability(
        entry_price=entry, quantity=quantity, net_profit_at_target=reward, tick_size=0.01
    )
    assert required > optimistic


async def test_quick_flip_paper_position_exits_at_bid_after_max_hold(tmp_path, paper_mode):
    db = await _new_db(tmp_path)
    fake = FakeKalshi(_market_payload(0.09, 0.11, 0.10))
    strategy = _quick_flip(db, fake, max_hold_minutes=30)
    strategy._calculate_dynamic_exit_price = AsyncMock(return_value=None)

    fresh = _qf_position(entry=0.10, stop=0.05)
    fresh.id = await db.add_position(fresh)
    results = await strategy.manage_live_positions()
    assert results["positions_closed"] == 0  # inside the hold window

    con = sqlite3.connect(db.db_path)
    con.execute(
        "UPDATE positions SET timestamp = ? WHERE id = ?",
        ((datetime.now() - timedelta(minutes=31)).isoformat(), fresh.id),
    )
    con.commit()
    con.close()

    results = await strategy.manage_live_positions()

    assert results["time_exits"] == 1
    assert results["positions_closed"] == 1
    logs = await db.get_all_trade_logs()
    assert len(logs) == 1
    assert logs[0].exit_price == pytest.approx(0.09)  # the bid, not the target
    assert "MAX HOLD EXIT" in logs[0].rationale
    expected = (0.09 - 0.10) * 100 - fresh.entry_fee - estimate_kalshi_fee(0.09, 100, maker=False)
    assert logs[0].pnl == pytest.approx(expected)
    assert await db.get_open_non_live_positions() == []


async def test_quick_flip_live_position_time_exit_uses_same_rule():
    position = _qf_position(
        entry=0.10, stop=0.05, opened_at=datetime.now() - timedelta(minutes=45), live=True
    )
    position.id = 7
    fake_db = SimpleNamespace(get_open_live_positions=AsyncMock(return_value=[position]))
    fake_client = SimpleNamespace(
        get_positions=AsyncMock(
            return_value={"market_positions": [{"ticker": "T", "market_exposure_dollars": "10.00"}]}
        ),
        get_market=AsyncMock(return_value=_market_payload(0.09, 0.11, 0.10)),
    )
    strategy = _quick_flip(fake_db, fake_client, max_hold_minutes=30)
    strategy.reconcile_persisted_live_positions = AsyncMock(return_value={})
    strategy._cancel_resting_exit_orders = AsyncMock(return_value=1)
    strategy._cut_losses_market_order = AsyncMock(return_value=True)
    strategy._calculate_dynamic_exit_price = AsyncMock(return_value=None)

    previous = settings.trading.live_trading_enabled
    try:
        settings.trading.live_trading_enabled = True
        results = await strategy.manage_live_positions()
    finally:
        settings.trading.live_trading_enabled = previous

    assert results["time_exits"] == 1
    strategy._cancel_resting_exit_orders.assert_awaited_once()
    strategy._cut_losses_market_order.assert_awaited_once()
    strategy._calculate_dynamic_exit_price.assert_not_awaited()


def test_quick_flip_max_hold_elapsed_handles_naive_and_aware_timestamps():
    strategy = _quick_flip(max_hold_minutes=30)
    recent = SimpleNamespace(timestamp=datetime.now() - timedelta(minutes=5))
    old_naive = SimpleNamespace(timestamp=datetime.now() - timedelta(minutes=30, seconds=1))
    old_aware = SimpleNamespace(timestamp=datetime.now(timezone.utc) - timedelta(minutes=40))

    assert strategy._max_hold_elapsed(recent) is False
    assert strategy._max_hold_elapsed(old_naive) is True
    assert strategy._max_hold_elapsed(old_aware) is True
    assert strategy._max_hold_elapsed(SimpleNamespace(timestamp=None)) is False


# ---------------------------------------------------------------------------
# 5. Enforcer windows
# ---------------------------------------------------------------------------


async def test_enforcer_counts_naive_local_timestamps(tmp_path):
    from src.strategies.portfolio_enforcer import PortfolioEnforcer

    db = await _new_db(tmp_path)
    now = datetime.now()  # naive local: the convention rows are written in
    await db.add_trade_log(
        TradeLog(
            market_id="T",
            side="YES",
            entry_price=0.1,
            exit_price=0.0,
            quantity=1000,
            pnl=-100.0,
            entry_timestamp=now - timedelta(minutes=5),
            exit_timestamp=now,
            rationale="x",
            strategy="quick_flip_scalping",
        )
    )
    await db.add_position(
        Position(
            market_id="T2",
            side="YES",
            entry_price=0.1,
            quantity=10,
            timestamp=now,
            strategy="quick_flip_scalping",
        )
    )
    enforcer = PortfolioEnforcer(db.db_path, portfolio_value=1000.0)
    await enforcer.initialize()

    assert await enforcer.get_daily_loss("quick_flip") == pytest.approx(100.0)
    assert await enforcer.get_trades_in_last_hour("quick_flip") == 2

    allowed, reason = await enforcer.check_trade(
        ticker="KXNCAAB-X-Y", side="no", amount=10.0, strategy="quick_flip"
    )
    assert not allowed
    assert "daily-loss budget" in reason


def test_enforcer_stored_timestamp_conversion():
    from src.strategies.portfolio_enforcer import PortfolioEnforcer

    convert = PortfolioEnforcer._stored_timestamp_to_utc
    local_now = datetime.now().replace(microsecond=0)
    utc_now = datetime.now(timezone.utc)

    # Naive values are local wall-clock time, in either stored separator style.
    for text in (local_now.isoformat(), local_now.isoformat(sep=" ")):
        converted = convert(text)
        assert converted is not None and converted.tzinfo is not None
        assert abs((converted - utc_now).total_seconds()) < 5

    # Values that carry an offset are honored as written.
    assert convert("2026-01-02T03:04:05+00:00") == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert convert("2026-01-02T03:04:05Z") == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert convert("2026-01-02T03:04:05-08:00") == datetime(2026, 1, 2, 11, 4, 5, tzinfo=timezone.utc)
    assert convert("") is None and convert(None) is None and convert("garbage") is None


async def test_enforcer_windows_exclude_old_rows_and_honor_offsets(tmp_path):
    from src.strategies.portfolio_enforcer import PortfolioEnforcer

    db = await _new_db(tmp_path)
    utc_now = datetime.now(timezone.utc)
    local_now = datetime.now()
    for pnl, entered, exited in (
        (-10.0, utc_now - timedelta(minutes=10), utc_now),  # offset-aware, today
        (-500.0, local_now - timedelta(days=3, minutes=5), local_now - timedelta(days=3)),  # old
    ):
        await db.add_trade_log(
            TradeLog(
                market_id="T",
                side="YES",
                entry_price=0.1,
                exit_price=0.0,
                quantity=10,
                pnl=pnl,
                entry_timestamp=entered,
                exit_timestamp=exited,
                rationale="x",
                strategy="quick_flip_scalping",
            )
        )
    enforcer = PortfolioEnforcer(db.db_path, portfolio_value=1000.0)
    await enforcer.initialize()

    assert await enforcer.get_daily_loss("quick_flip") == pytest.approx(10.0)
    assert await enforcer.get_trades_in_last_hour("quick_flip") == 1


# ---------------------------------------------------------------------------
# 6. Market-prior snapshot sampling
# ---------------------------------------------------------------------------


async def test_snapshot_sampling_uses_local_naive_time_and_drops_post_close(tmp_path):
    db = await _new_db(tmp_path)
    now_local = datetime.now().replace(microsecond=0)
    now_utc = datetime.now(timezone.utc).replace(microsecond=0)
    close_ts = int(now_utc.timestamp()) + 2 * 3600  # closes two hours from now

    insert = (
        "INSERT INTO market_snapshots (timestamp, ticker, yes_bid, yes_ask, no_bid, no_ask, "
        "book_top_5_json, last_trade_json, market_status, volume) VALUES (?,?,?,?,?,?,?,?,?,?)"
    )
    con = sqlite3.connect(db.db_path)
    # A: local-naive snapshot taken now -> exactly 2h before the close.
    con.execute(insert, (now_local.isoformat(), "A", 0.40, 0.42, 0.58, 0.60, "{}", "{}", "active", 100))
    # A: local-naive snapshot 5h AFTER the close (market still listed) -> look-ahead.
    con.execute(
        insert,
        ((now_local + timedelta(hours=7)).isoformat(), "A", 0.90, 0.94, 0.06, 0.10, "{}", "{}", "active", 100),
    )
    # B: offset-aware snapshot one hour ago -> 3h before the close, not shifted twice.
    con.execute(
        insert,
        ((now_utc - timedelta(hours=1)).isoformat(), "B", 0.20, 0.22, 0.78, 0.80, "{}", "{}", "active", 100),
    )
    # C: snapshot taken exactly at the close -> dropped.
    con.execute(
        insert,
        ((now_local + timedelta(hours=2)).isoformat(), "C", 0.50, 0.52, 0.48, 0.50, "{}", "{}", "active", 100),
    )
    con.commit()
    con.close()
    await db.upsert_market_outcomes(
        [
            {"ticker": t, "result": "yes", "status": "settled", "close_ts": close_ts, "category": None}
            for t in ("A", "B", "C")
        ]
    )

    samples = {row[0]: row for row in await db.sample_settled_snapshot_rows()}

    assert set(samples) == {"A", "B"}
    assert samples["A"][1] == pytest.approx(0.41)  # the pre-close mid, not the 0.92 post-close one
    assert samples["A"][2] == pytest.approx(2.0, abs=0.01)
    assert samples["B"][2] == pytest.approx(3.0, abs=0.01)


# ---------------------------------------------------------------------------
# 7. Market making
# ---------------------------------------------------------------------------


def _mm_market():
    return Market(
        market_id="T",
        title="t",
        yes_price=0.5,
        no_price=0.5,
        volume=50000,
        expiration_ts=int(datetime.now().timestamp()) + 5 * 86400,
        category="x",
        status="active",
        last_updated=datetime.now(),
    )


async def test_market_making_bid_never_reaches_the_ask():
    from src.strategies.market_making import AdvancedMarketMaker

    maker = AdvancedMarketMaker(None, None, None, capital=1000.0)
    # YES mid 0.50 (bid .49 / ask .51), model says 0.60: the edge side used to bid mid + spread/2.
    opp = await maker._calculate_market_making_opportunity(
        _mm_market(), 0.50, 0.50, 0.60, 0.8, yes_ask=0.51, no_ask=0.51, tick_size=0.01
    )

    assert opp is not None
    assert opp.optimal_yes_bid <= 0.51 - 0.01 + 1e-9
    assert opp.optimal_no_bid <= 0.51 - 0.01 + 1e-9
    assert opp.optimal_yes_ask > opp.optimal_yes_bid
    assert opp.optimal_no_ask > opp.optimal_no_bid

    # Without a known ask the bid stays a tick under the mid.
    blind = await maker._calculate_market_making_opportunity(_mm_market(), 0.50, 0.50, 0.60, 0.8)
    assert blind.optimal_yes_bid <= 0.49 + 1e-9


def test_market_making_sizes_come_from_dollars():
    from src.strategies.market_making import AdvancedMarketMaker

    maker = AdvancedMarketMaker(None, None, None, capital=1000.0)
    max_markets = max(1, int(getattr(settings.trading, "max_concurrent_markets", 10) or 1))
    per_market = 1000.0 / max_markets

    yes_size, no_size = maker._calculate_optimal_sizes(
        0.10, -0.10, 0.05, 0.8, yes_price=0.50, no_price=0.50
    )
    kelly = min(0.25, (0.10 * 0.8) / 0.5)
    assert yes_size == int(per_market * kelly / 0.50)
    assert no_size == int(per_market * 0.05 / 0.50)
    # Dollars at risk never exceed the fraction of the per-market budget.
    assert yes_size * 0.50 <= per_market * 0.25 + 1e-9

    # The old code produced int(1000 * kelly) = 160+ CONTRACTS regardless of capital.
    tiny = AdvancedMarketMaker(None, None, None, capital=5.0)
    assert tiny._calculate_optimal_sizes(0.10, -0.10, 0.05, 0.8, yes_price=0.50, no_price=0.50) == (0, 0)
    # No dollar budget -> nothing is quoted.
    unfunded = AdvancedMarketMaker(None, None, None)
    assert unfunded._calculate_optimal_sizes(0.10, 0.10, 0.05, 0.8, yes_price=0.5, no_price=0.5) == (0, 0)


async def test_market_making_resolves_capital_from_balance_times_allocation():
    from src.strategies.market_making import AdvancedMarketMaker

    maker = AdvancedMarketMaker(None, FakeKalshi(None, balance_cents=50000), None)
    allocation = float(getattr(settings.trading, "market_making_allocation", 0.0) or 0.0)
    assert await maker._resolve_capital() == pytest.approx(500.0 * allocation)

    broken = AdvancedMarketMaker(None, SimpleNamespace(get_balance=AsyncMock(side_effect=RuntimeError)), None)
    assert await broken._resolve_capital() == 0.0


async def test_market_making_crossing_paper_order_fills_at_ask_with_taker_fee(tmp_path, paper_mode):
    from src.strategies.market_making import AdvancedMarketMaker, LimitOrder

    db = await _new_db(tmp_path)
    info = _market_payload(0.49, 0.50, 0.50)
    info["market"].pop("fee_type")  # standard schedule: maker and taker fees differ
    maker = AdvancedMarketMaker(db, FakeKalshi(info), object(), capital=100.0)

    order = LimitOrder(
        market_id="T", side="YES", action="buy", price=0.55, quantity=10, target_price=0.60
    )
    assert await maker._place_limit_order(order) is True

    position = await db.get_position_by_market_and_side("T", "YES")
    assert position is not None
    assert position.entry_price == pytest.approx(0.50)  # the ask, not the 0.55 order price
    assert position.entry_fee == pytest.approx(estimate_kalshi_fee(0.50, 10, maker=False))
    assert position.entry_fee > estimate_kalshi_fee(0.50, 10, maker=True)
    assert "TAKER" in position.rationale
    assert maker.paper_taker_entries_filled == 1


async def test_market_making_resting_bid_is_not_filled_at_placement(tmp_path, paper_mode):
    from src.strategies.market_making import AdvancedMarketMaker, LimitOrder

    db = await _new_db(tmp_path)
    maker = AdvancedMarketMaker(db, FakeKalshi(_market_payload(0.49, 0.52, 0.50)), object(), capital=100.0)

    order = LimitOrder(
        market_id="T", side="YES", action="buy", price=0.50, quantity=10, target_price=0.55
    )
    assert await maker._place_limit_order(order) is True

    assert await db.get_position_by_market_and_side("T", "YES") is None
    resting = await db.get_simulated_orders(strategy="market_making", status="resting")
    assert len(resting) == 1 and resting[0].action == "buy"


# ---------------------------------------------------------------------------
# 8. Portfolio optimizer Kelly
# ---------------------------------------------------------------------------


def _optimizer():
    from src.strategies.portfolio_optimization import AdvancedPortfolioOptimizer

    optimizer = AdvancedPortfolioOptimizer(None, None, None)
    optimizer.total_capital = 1000.0
    return optimizer


def test_kelly_is_computed_for_the_held_side():
    optimizer = _optimizer()
    no_side = _opportunity("NOSIDE", 0.30, 0.45)      # hold NO: p=0.70 at price 0.55
    yes_low = _opportunity("YES_LOWP", 0.40, 0.25)    # hold YES below 50c
    yes_big = _opportunity("YES_BIG", 0.80, 0.60)
    no_edge = _opportunity("NONE", 0.50, 0.50)

    fractions = optimizer._calculate_kelly_fractions([no_side, yes_low, yes_big, no_edge])

    assert no_side.kelly_fraction == pytest.approx((0.70 - 0.55) / 0.45)
    assert yes_low.kelly_fraction == pytest.approx((0.40 - 0.25) / 0.75)
    assert yes_big.kelly_fraction == pytest.approx((0.80 - 0.60) / 0.40)
    assert no_edge.kelly_fraction == 0.0
    assert fractions["NOSIDE"] > 0 and fractions["YES_LOWP"] > 0 and fractions["YES_BIG"] > 0
    assert fractions["NONE"] == 0.0
    for value in fractions.values():
        assert 0.0 <= value <= optimizer.max_position_fraction


def test_correlation_adjustment_handles_a_single_opportunity():
    optimizer = _optimizer()
    adjusted = optimizer._apply_correlation_adjustments({"ONLY": 0.02}, np.eye(1))
    assert adjusted == {"ONLY": pytest.approx(0.02)}


def test_cap_allocation_at_kelly_drops_zero_and_nan():
    from src.strategies.portfolio_optimization import AdvancedPortfolioOptimizer

    capped = AdvancedPortfolioOptimizer._cap_allocation_at_kelly(
        {"A": 0.25, "B": 0.25, "C": 0.01, "D": 0.25, "E": 0.25},
        {"A": 0.02, "B": 0.0, "C": 0.05, "D": float("nan")},
    )
    assert capped == {"A": pytest.approx(0.02), "C": pytest.approx(0.01)}


async def test_optimizer_allocations_never_exceed_fractional_kelly():
    optimizer = _optimizer()
    opps = [
        _opportunity("NOSIDE", 0.30, 0.45),
        _opportunity("YES_LOWP", 0.40, 0.25),
        _opportunity("YES_BIG", 0.80, 0.60),
        _opportunity("YES_TINY", 0.56, 0.50, 0.5),
    ]
    caps = _optimizer()._calculate_kelly_fractions(
        [_opportunity(o.market_id, o.predicted_probability, o.market_probability, o.confidence) for o in opps]
    )

    result = await optimizer.optimize_portfolio(opps)

    assert result.allocations, "positive-Kelly opportunities should receive capital"
    for market_id, fraction in result.allocations.items():
        assert np.isfinite(fraction)
        assert 0 < fraction <= caps[market_id] + 1e-9


async def test_optimizer_single_opportunity_is_kelly_sized_not_a_25pct_fallback():
    cap = _optimizer()._calculate_kelly_fractions([_opportunity("SOLO", 0.80, 0.60)])["SOLO"]
    assert cap > 0

    result = await _optimizer().optimize_portfolio([_opportunity("SOLO", 0.80, 0.60)])

    assert set(result.allocations) <= {"SOLO"}
    for fraction in result.allocations.values():
        assert np.isfinite(fraction)
        assert fraction <= cap + 1e-9

    # A single zero-edge opportunity gets nothing (it used to get 25% / 3%).
    flat = await _optimizer().optimize_portfolio([_opportunity("FLAT", 0.50, 0.50)])
    assert flat.allocations == {}


# ---------------------------------------------------------------------------
# 9. Outcome meta-model
# ---------------------------------------------------------------------------


class _RowsDb:
    def __init__(self, rows=None, error=None):
        self.rows = rows or []
        self.error = error

    async def get_calibration_feature_rows(self, limit=2000):
        if self.error:
            raise self.error
        return self.rows


def _calibration_rows(*, calibrated: bool, n: int = 300, seed: int = 0):
    rng = np.random.default_rng(seed)
    rows = []
    for _ in range(n):
        if calibrated:
            p = float(rng.uniform(0.05, 0.95))
            rows.append(
                {
                    "predicted_probability": p,
                    "outcome": int(rng.random() < p),
                    "payload": {"side": "YES", "entry_price": p},
                }
            )
        else:  # overconfident: says 60-95%, truth is a coin flip
            p = float(rng.uniform(0.6, 0.95))
            rows.append(
                {
                    "predicted_probability": p,
                    "outcome": int(rng.random() < 0.5),
                    "payload": {"side": "YES", "entry_price": 0.5},
                }
            )
    return rows


async def test_outcome_model_failed_guard_does_not_resurrect_stale_model(tmp_path, monkeypatch):
    from src.ml import outcome_model as om

    path = str(tmp_path / "meta.json")
    om.reset_model_cache()
    try:
        first = await om.get_outcome_model(
            _RowsDb(_calibration_rows(calibrated=False)), model_path=path, force_retrain=True
        )
        assert first is not None and first.is_trained
        assert os.path.exists(path)

        # Retrain runs on new data but abstains (fit() returns False).
        monkeypatch.setattr(om.OutcomeMetaModel, "fit", lambda self, rows: False)
        second = await om.get_outcome_model(
            _RowsDb(_calibration_rows(calibrated=True)), model_path=path, force_retrain=True
        )

        assert second is None
        assert not os.path.exists(path), "the stale model file must not stay in use"
    finally:
        om.reset_model_cache()


async def test_outcome_model_real_guard_failure_returns_none(tmp_path):
    from src.ml import outcome_model as om

    rows = _calibration_rows(calibrated=True)
    candidate = om.OutcomeMetaModel()
    if candidate.fit(om.rows_from_calibration_records(rows)):
        pytest.skip("calibrated sample unexpectedly beat the baseline")

    path = str(tmp_path / "meta.json")
    om.reset_model_cache()
    try:
        stale = await om.get_outcome_model(
            _RowsDb(_calibration_rows(calibrated=False)), model_path=path, force_retrain=True
        )
        assert stale is not None
        assert await om.get_outcome_model(_RowsDb(rows), model_path=path, force_retrain=True) is None
    finally:
        om.reset_model_cache()


async def test_outcome_model_falls_back_to_disk_only_when_training_cannot_run(tmp_path):
    from src.ml import outcome_model as om

    path = str(tmp_path / "meta.json")
    om.reset_model_cache()
    try:
        trained = await om.get_outcome_model(
            _RowsDb(_calibration_rows(calibrated=False)), model_path=path, force_retrain=True
        )
        assert trained is not None

        # The row fetch raises -> training could not run -> persisted model is used.
        from_error = await om.get_outcome_model(
            _RowsDb(error=RuntimeError("db down")), model_path=path, force_retrain=True
        )
        assert from_error is not None and from_error.is_trained

        # No rows at all -> same fallback, and the file is left alone.
        from_empty = await om.get_outcome_model(_RowsDb([]), model_path=path, force_retrain=True)
        assert from_empty is not None and from_empty.is_trained
        assert os.path.exists(path)
    finally:
        om.reset_model_cache()


# ---------------------------------------------------------------------------
# 10. Safe compounder
# ---------------------------------------------------------------------------


def test_safe_compounder_probability_reference_is_the_live_book():
    from src.strategies import safe_compounder as sc

    assert sc.current_yes_reference(0.04, 0.06) == pytest.approx(0.05)
    assert sc.current_yes_reference(0.04, 0.0) == pytest.approx(0.04)  # bid fallback
    assert sc.current_yes_reference(0.0, 0.06) is None
    assert sc.current_yes_reference(None, None) is None

    assert sc.book_moved_against_no(0.13, 0.03) is True
    assert sc.book_moved_against_no(0.04, 0.03) is False  # within one tick
    assert sc.book_moved_against_no(0.02, 0.05) is False  # moved in NO's favor
    assert sc.book_moved_against_no(0.05, 0.0) is False   # no last trade to compare


def _sc_market(ticker, *, yes_bid, yes_ask, last):
    return {
        "ticker": ticker,
        "title": "Some market",
        "volume": 5000,
        "close_time": (datetime.now(timezone.utc) + timedelta(hours=20)).isoformat(),
        "yes_bid_dollars": f"{yes_bid:.4f}",
        "yes_ask_dollars": f"{yes_ask:.4f}",
        "no_bid_dollars": f"{1 - yes_ask:.4f}" if yes_ask else "0",
        "no_ask_dollars": f"{1 - yes_bid:.4f}" if yes_bid else "0",
        "last_price_dollars": f"{last:.4f}",
    }


def test_safe_compounder_candidates_skip_stale_and_missing_quotes():
    from src.strategies import safe_compounder as sc

    compounder = sc.SafeCompounder(client=FakeKalshi(None), dry_run=True)
    markets = [
        _sc_market("GOOD", yes_bid=0.04, yes_ask=0.06, last=0.05),
        # Stale last trade 0.03 while YES is now bid 0.12: the old "edge" was 0.99 - 0.88.
        _sc_market("MOVED", yes_bid=0.12, yes_ask=0.14, last=0.03),
        # No last trade and no YES bid: used to read as a 99% NO probability.
        _sc_market("EMPTY", yes_bid=0.0, yes_ask=0.0, last=0.0),
    ]

    candidates = {c["ticker"]: c for c in compounder._find_no_candidates(markets)}

    assert set(candidates) == {"GOOD"}
    assert candidates["GOOD"]["_true_no_prob"] == pytest.approx(
        sc.estimate_true_no_prob(0.05, candidates["GOOD"]["_hours_to_expiry"])
    )


async def test_safe_compounder_orderbook_check_rebases_on_fresh_book():
    from src.strategies import safe_compounder as sc

    class BookClient(FakeKalshi):
        def __init__(self, books):
            super().__init__(None)
            self.books = books

        async def get_orderbook(self, ticker, depth=10):
            return {"orderbook": self.books[ticker]}

    deep = [[p, 500] for p in (0.05, 0.04, 0.03)]
    books = {
        # Listing said last 0.03 but the fresh book has YES bid 0.12 -> NO ask 0.88.
        "MOVED": {"yes_dollars": [[0.12, 500], [0.11, 500]], "no_dollars": [[0.86, 500], [0.85, 500]]},
        "GOOD": {"yes_dollars": deep, "no_dollars": [[0.94, 500], [0.93, 500], [0.92, 500]]},
    }
    compounder = sc.SafeCompounder(client=BookClient(books), dry_run=True, min_confidence=0.0)
    candidates = []
    for ticker in ("MOVED", "GOOD"):
        market = _sc_market(ticker, yes_bid=0.03, yes_ask=0.05, last=0.03 if ticker == "MOVED" else 0.05)
        market.update({"_true_no_prob": 0.99, "_hours_to_expiry": 20.0, "_days_to_expiry": 0.8})
        candidates.append(market)

    found = {o["ticker"]: o for o in await compounder._check_orderbook_and_price(candidates)}

    assert "MOVED" not in found
    for opp in found.values():
        # The probability comes from the fresh mid, never the stale 0.99 candidate value.
        assert opp["true_no_prob"] == pytest.approx(sc.estimate_true_no_prob(0.055, 20.0))
        assert opp["edge"] == pytest.approx(opp["true_no_prob"] - opp["lowest_no_ask"])


async def test_safe_compounder_deploys_no_more_than_available_cash():
    from src.strategies import safe_compounder as sc

    compounder = sc.SafeCompounder(client=FakeKalshi(None), dry_run=True)
    opportunities = [
        {
            "ticker": f"T{i}",
            "title": "",
            "our_price": 0.87,
            "lowest_no_ask": 0.88,
            "true_no_prob": 0.99,
            "edge": 0.11,
            "profit": 0.13,
            "roi_pct": 15,
            "annualized_roi": 100,
            "days_to_expiry": 1,
        }
        for i in range(30)
    ]

    with contextlib.redirect_stdout(io.StringIO()):
        stats = await compounder._place_resting_orders(
            opportunities, account_value=100000, cash=20000  # $1000 account, $200 cash
        )

    assert stats["placed"] >= 1
    assert stats["total_deployed"] <= 20000 + 1e-6
    assert stats["placed"] < 30


# ---------------------------------------------------------------------------
# 11. Weather scan guardrails
# ---------------------------------------------------------------------------


async def test_enforcer_max_allowed_amount_matches_check_trade(tmp_path):
    from src.strategies.portfolio_enforcer import PortfolioEnforcer

    db = await _new_db(tmp_path)
    enforcer = PortfolioEnforcer(
        db.db_path, portfolio_value=1000.0, max_event_pct=0.12, max_portfolio_usage_pct=0.5
    )
    await enforcer.initialize()
    ticker, title = "KXHIGHNY-26NOV18-B48.5", "Highest temperature in NYC"

    cap = await enforcer.max_allowed_amount(ticker=ticker, title=title)
    assert cap is not None and 0 < cap <= 1000.0 * enforcer.max_position_pct + 1e-9
    allowed, _ = await enforcer.check_trade(ticker=ticker, side="no", amount=cap, title=title)
    assert allowed
    allowed, _ = await enforcer.check_trade(ticker=ticker, side="no", amount=cap + 0.5, title=title)
    assert not allowed

    # Existing same-event exposure shrinks the headroom (12% of $1000 = $120 per event).
    held = {
        "KXHIGHNY-26NOV18-B50.5": 40.0,
        "KXHIGHNY-26NOV18-B52.5": 40.0,
        "KXHIGHNY-26NOV18-B54.5": 30.0,
    }
    headroom = await enforcer.max_allowed_amount(ticker=ticker, title=title, current_positions=held)
    assert headroom == pytest.approx(min(cap, 10.0))
    allowed, _ = await enforcer.check_trade(
        ticker=ticker, side="no", amount=headroom, title=title, current_positions=held
    )
    assert allowed

    full = dict(held, **{"KXHIGHNY-26NOV18-T56": 30.0})
    assert await enforcer.max_allowed_amount(ticker=ticker, title=title, current_positions=full) == 0.0

    unknown_value = PortfolioEnforcer(db.db_path, portfolio_value=0.0)
    assert await unknown_value.max_allowed_amount(ticker=ticker, title=title) is None


def test_enforcer_weather_scan_bucket_has_a_daily_loss_budget(tmp_path):
    from src.strategies.portfolio_enforcer import PortfolioEnforcer, STRATEGY_WEATHER_SCAN

    enforcer = PortfolioEnforcer(str(tmp_path / "x.db"), portfolio_value=1000.0)
    assert enforcer._normalize_strategy("weather_scan") == STRATEGY_WEATHER_SCAN
    limits = enforcer.limits_for("weather_scan")
    assert limits.daily_loss_budget_pct is not None and limits.daily_loss_budget_pct > 0


def _weather_candidate(ticker):
    from src.jobs.weather_scan import WeatherScanCandidate

    return WeatherScanCandidate(
        event_ticker="KXHIGHNY-26NOV18",
        market_ticker=ticker,
        title="Highest temperature in NYC",
        side="YES",
        entry_price=0.50,
        # Within the scan's market-disagreement guard (model - price <= 0.35).
        model_yes_probability=0.80,
        side_win_probability=0.80,
        net_edge=0.30,
        gross_edge=0.40,
        quality=0.9,
        lead_days=1.0,
        method="ensemble",
        station_verified=True,
        kelly_fraction=0.03,
    )


async def _run_weather_candidate(tmp_path, monkeypatch, *, held=None, trade_logs=()):
    """Drive _execute_candidate with a fake client; capture what reaches the executor."""
    from src.jobs import execute as execute_module
    from src.jobs import weather_scan
    from src.strategies.portfolio_enforcer import PortfolioEnforcer

    ticker = "KXHIGHNY-26NOV18-B48.5"
    db = await _new_db(tmp_path)
    for index, (held_ticker, cost) in enumerate((held or {}).items()):
        await db.add_position(
            Position(
                market_id=held_ticker,
                side="NO",
                entry_price=0.50,
                quantity=cost / 0.50,
                timestamp=datetime.now() - timedelta(hours=3 + index),
                strategy="weather_scan",
                contracts_cost=cost,
                entry_order_id=f"sim{index}",
            )
        )
    for log in trade_logs:
        await db.add_trade_log(log)

    captured = {"check_trade": [], "executed": []}
    original_check = PortfolioEnforcer.check_trade

    async def _spy_check(self, *args, **kwargs):
        captured["check_trade"].append(kwargs)
        captured["cap"] = await self.max_allowed_amount(
            ticker=kwargs["ticker"],
            title=kwargs.get("title", ""),
            current_positions=kwargs.get("current_positions"),
        )
        return await original_check(self, *args, **kwargs)

    async def _fake_execute(position, live_mode, db_manager, kalshi_client, **kwargs):
        captured["executed"].append(position)
        return True

    monkeypatch.setattr(PortfolioEnforcer, "check_trade", _spy_check)
    monkeypatch.setattr(execute_module, "execute_position", _fake_execute)
    monkeypatch.setattr(settings.trading, "max_event_concentration_pct", 0.12, raising=False)
    monkeypatch.setattr(settings.trading, "max_portfolio_usage_pct", 1.0, raising=False)

    market = _market_payload(0.48, 0.50, 0.49, ticker=ticker)["market"]
    fake = FakeKalshi({"market": market}, balance_cents=100000)  # $1000
    ok = await weather_scan._execute_candidate(
        db_manager=db,
        kalshi_client=fake,
        candidate=_weather_candidate(ticker),
        market=market,
        live_mode=False,
    )
    return ok, captured


async def test_weather_scan_passes_exposures_and_strategy_and_sizes_down(tmp_path, monkeypatch, paper_mode):
    from src.strategies.portfolio_enforcer import STRATEGY_WEATHER_SCAN

    # $100 already deployed in this event -> $20 of per-event headroom (12% of $1000),
    # below the $30 Kelly cap (3% of balance at 0.50 = 60 contracts).
    held = {"KXHIGHNY-26NOV18-B50.5": 50.0, "KXHIGHNY-26NOV18-B52.5": 50.0}
    ok, captured = await _run_weather_candidate(tmp_path, monkeypatch, held=held)

    assert captured["check_trade"], "the enforcer must be consulted"
    call = captured["check_trade"][0]
    assert call["strategy"] == STRATEGY_WEATHER_SCAN
    assert call["current_positions"] == pytest.approx(held)

    # Sized DOWN to the cap instead of being rejected.
    assert ok is True
    assert len(captured["executed"]) == 1
    quantity = captured["executed"][0].quantity
    assert 1 <= quantity < 60
    assert quantity * 0.50 <= 20.0 + 1e-9
    assert call["amount"] == pytest.approx(quantity * 0.50)


async def test_weather_scan_skips_when_cap_leaves_less_than_one_contract(tmp_path, monkeypatch, paper_mode):
    # $119.80 of the $120 event cap is used: $0.20 of headroom cannot buy a 0.50 contract.
    held = {"KXHIGHNY-26NOV18-B50.5": 60.0, "KXHIGHNY-26NOV18-B52.5": 59.8}
    ok, captured = await _run_weather_candidate(tmp_path, monkeypatch, held=held)

    assert ok is False
    assert captured["executed"] == []


async def test_weather_scan_respects_daily_loss_budget(tmp_path, monkeypatch, paper_mode):
    now = datetime.now()
    loss = TradeLog(
        market_id="KXHIGHCHI-26NOV17-B40.5",
        side="NO",
        entry_price=0.5,
        exit_price=0.0,
        quantity=200,
        pnl=-100.0,  # 10% of the $1000 balance, over the 5% budget
        entry_timestamp=now - timedelta(hours=2),
        exit_timestamp=now,
        rationale="x",
        strategy="weather_scan",
    )
    ok, captured = await _run_weather_candidate(tmp_path, monkeypatch, trade_logs=[loss])

    assert ok is False
    assert captured["executed"] == []
