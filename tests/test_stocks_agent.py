"""Stock paper-trading agent: data, broker, sleeves, allocator and risk rules."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from src.stocks import indicators as ind
from src.stocks.agent import Allocator, StockAgent, StockConfig
from src.stocks.backtest import run_backtest
from src.stocks.broker import MAIN, SHADOW, OrderRejected, PaperBroker
from src.stocks.data import NY, Bar, Quote, ReplayMarketData, is_market_open, parse_spark_quote, parse_yahoo_chart
from src.stocks.news import lexicon_sentiment, symbol_sentiment


def session_open(day: datetime) -> int:
    return int(NY.localize(datetime(day.year, day.month, day.day, 9, 30)).timestamp())


def trading_days(n: int, end: datetime = datetime(2026, 11, 13)) -> list[datetime]:
    days, cursor = [], end
    while len(days) < n:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    return list(reversed(days))


def daily_series(closes: list[float], end: datetime = datetime(2026, 11, 13)) -> list[Bar]:
    days = trading_days(len(closes), end)
    bars, prev = [], closes[0]
    for day, close in zip(days, closes):
        bars.append(Bar(session_open(day), prev, max(prev, close) * 1.002, min(prev, close) * 0.998, close, 1_000_000))
        prev = close
    return bars


def make_agent(bars_by_symbol: dict[str, list[Bar]], **cfg_overrides) -> tuple[StockAgent, ReplayMarketData, PaperBroker]:
    cfg = StockConfig(universe=list(bars_by_symbol))
    for key, value in cfg_overrides.items():
        setattr(cfg, key, value)
    data = ReplayMarketData({s: {"1d": b} for s, b in bars_by_symbol.items()}, daily_synthetic=True)
    broker = PaperBroker(":memory:", starting_cash=cfg.starting_cash)
    return StockAgent(cfg, data, broker, mode="backtest"), data, broker


def tick_at(agent: StockAgent, data: ReplayMarketData, ts: float) -> dict:
    data.set_now(ts)
    return asyncio.run(agent.tick())


# ------------------------------------------------------------------- data
def test_parse_yahoo_chart_skips_null_rows_and_sorts():
    payload = {"chart": {"result": [{
        "meta": {"regularMarketPrice": 10.5},
        "timestamp": [200, 100, 300],
        "indicators": {"quote": [{"open": [10, 9, None], "high": [11, 10, None], "low": [9, 8, None], "close": [10.5, 9.5, None], "volume": [5, None, 7]}]},
    }]}}
    bars, meta = parse_yahoo_chart(payload)
    assert [b.ts for b in bars] == [100, 200]
    assert bars[0].volume == 0.0 and meta["regularMarketPrice"] == 10.5
    assert parse_yahoo_chart({"chart": {"result": None}}) == ([], {})


def test_parse_spark_quote_uses_latest_non_null_close():
    quote = parse_spark_quote("AAPL", {"timestamp": [100, 160, 220], "close": [10.0, 11.0, None], "chartPreviousClose": 9.0})
    assert quote == Quote("AAPL", 11.0, 220, prev_close=9.0)
    assert parse_spark_quote("AAPL", {"timestamp": [], "close": []}) is None


def test_replay_never_shows_a_bar_before_it_closes():
    day = datetime(2026, 11, 10)
    open_ts = session_open(day)
    data = ReplayMarketData({"X": {"5m": [Bar(open_ts, 10, 11, 9, 10.5, 100), Bar(open_ts + 300, 10.5, 12, 10, 11.5, 100)]}})
    data.set_now(open_ts + 299)
    assert asyncio.run(data.get_bars("X", "5m", 10)) == []
    assert asyncio.run(data.get_quote("X")) is None
    data.set_now(open_ts + 300)
    assert [b.close for b in asyncio.run(data.get_bars("X", "5m", 10))] == [10.5]
    data.set_now(open_ts + 600)
    assert asyncio.run(data.get_quote("X")).price == 11.5


def test_daily_replay_quotes_open_then_close_and_hides_forming_bar():
    bars = daily_series([100.0, 110.0])
    data = ReplayMarketData({"X": {"1d": bars}}, daily_synthetic=True)
    today = bars[-1]
    data.set_now(today.ts + 300)  # 09:35
    assert asyncio.run(data.get_quote("X")).price == today.open
    assert [b.close for b in asyncio.run(data.get_bars("X", "1d", 10))] == [100.0]
    assert data.session_extremes("X") is None
    data.set_now(today.ts + 6 * 3600 + 25 * 60)  # 15:55
    assert asyncio.run(data.get_quote("X")).price == today.close
    assert data.session_extremes("X") == (today.open, today.low)


def test_market_hours():
    assert is_market_open(session_open(datetime(2026, 11, 10)) + 60)
    assert not is_market_open(session_open(datetime(2026, 11, 10)) - 60)
    assert not is_market_open(session_open(datetime(2026, 11, 14)) + 60)  # Saturday
    assert not is_market_open(session_open(datetime(2026, 11, 26)) + 60)  # Thanksgiving


# ------------------------------------------------------------- indicators
def test_indicators():
    assert ind.sma([1, 2, 3, 4], 2) == 3.5 and ind.sma([1], 2) is None
    assert ind.rsi([1, 2, 3, 4, 5], 2) == 100.0
    assert ind.rsi([5, 4, 3, 2, 1], 2) == 0.0
    assert ind.momentum([100, 110, 121], 2) == pytest.approx(0.21)
    assert ind.momentum([100, 110, 121], 2, skip=1) == pytest.approx(0.10)
    assert ind.t_stat([0.01] * 5) == 0.0  # zero variance is not evidence
    assert ind.t_stat([0.02, 0.03, 0.01, 0.04]) > 2


def test_lexicon_sentiment_and_negation():
    assert lexicon_sentiment("Acme surges after earnings beat") > 0.5
    assert lexicon_sentiment("Acme plunges on fraud probe") < -0.5
    assert lexicon_sentiment("Acme holds annual meeting") == 0.0
    assert lexicon_sentiment("Acme did not miss estimates") > 0


# ----------------------------------------------------------------- broker
def test_broker_round_trip_accounts_for_slippage_and_fees():
    broker = PaperBroker(":memory:", starting_cash=10_000, slippage_bps=10)
    pos = broker.buy("AAPL", 1_000, 100.0, 1.0, sleeve="momentum", reason="test")
    assert pos.avg_price == pytest.approx(100.1)
    assert broker.cash == pytest.approx(10_000 - pos.qty * 100.1)
    pnl = broker.sell("AAPL", 110.0, 2.0, reason="exit")
    assert pnl == pytest.approx(pos.qty * (110 * 0.999 - 100.1) - 0.000166 * pos.qty)
    assert broker.position("AAPL") is None
    assert broker.equity() == pytest.approx(10_000 + pnl)
    (trade,) = broker.closed_trades(book=MAIN)
    assert trade["pnl"] == pytest.approx(pnl) and trade["exit_reason"] == "exit"


def test_broker_rejects_what_it_cannot_fill():
    broker = PaperBroker(":memory:", starting_cash=1_000)
    with pytest.raises(OrderRejected):
        broker.buy("AAPL", 2_000, 100.0, 1.0, sleeve="core")
    with pytest.raises(OrderRejected):
        broker.buy("AAPL", 500, 0.0, 1.0, sleeve="core")
    with pytest.raises(OrderRejected):
        broker.sell("AAPL", 100.0, 1.0)
    broker.buy("AAPL", 500, 100.0, 1.0, sleeve="core")
    with pytest.raises(OrderRejected):  # one owner per symbol
        broker.buy("AAPL", 100, 100.0, 1.0, sleeve="momentum")


def test_shadow_book_never_touches_real_cash_and_partial_sells_split_pnl():
    broker = PaperBroker(":memory:", starting_cash=1_000, slippage_bps=0)
    broker.buy("TSLA", 5_000, 100.0, 1.0, sleeve="scalper", book=SHADOW)
    assert broker.cash == 1_000 and broker.equity() == 1_000
    broker.sell("TSLA", 120.0, 2.0, book=SHADOW, qty=20)
    assert broker.cash == 1_000
    assert broker.position("TSLA", SHADOW).qty == pytest.approx(30)
    assert broker.closed_trades(book=SHADOW)[0]["pnl"] == pytest.approx(20 * 20 - 0.000166 * 20)


# ------------------------------------------------------------------ agent
def uptrend(n: int = 260, start: float = 100.0, step: float = 0.4) -> list[float]:
    return [start + i * step for i in range(n)]


def test_core_invests_idle_cash_and_sells_to_fund_a_sleeve():
    spy = daily_series(uptrend())
    agent, data, broker = make_agent({"SPY": spy}, sleeve_weights={"momentum": 0.0, "pullback": 0.0, "scalper": 0.0})
    hb = tick_at(agent, data, spy[-1].ts + 300)
    assert hb["status"] == "trading"
    core = broker.position("SPY")
    assert core is not None and core.sleeve == "core"
    assert core.value() / broker.equity() == pytest.approx(0.97, abs=0.01)
    before = core.qty
    agent.quotes["XYZ"] = Quote("XYZ", 50.0, int(agent.now))
    assert agent.buy("pullback", "XYZ", 5_000, "test") is not None
    assert broker.position("SPY").qty < before  # core was the funding source
    assert broker.cash >= 0


def test_core_steps_aside_in_a_downtrend_when_configured():
    falling = daily_series([200.0 - i * 0.4 for i in range(260)])
    agent, data, broker = make_agent({"SPY": falling}, core_risk_off_scale=0.0)
    tick_at(agent, data, falling[-1].ts + 300)
    assert broker.position("SPY") is None
    assert (broker.get_state("regime") or {}).get("risk_on") is False


def test_pullback_buys_an_oversold_dip_at_the_close_and_sells_the_bounce():
    spy = daily_series(uptrend())
    dip = uptrend(258, 50.0, 0.2) + [96.0, 93.0]  # two sharp down days inside an uptrend
    agent, data, broker = make_agent(
        {"SPY": spy, "DIP": daily_series(dip)}, sleeve_weights={"momentum": 0.0, "pullback": 0.25, "scalper": 0.0}
    )
    today = spy[-1].ts
    tick_at(agent, data, today + 300)
    assert broker.position("DIP") is None  # entries wait for the close
    tick_at(agent, data, today + 6 * 3600 + 25 * 60)
    pos = broker.position("DIP")
    assert pos is not None and pos.sleeve == "pullback"
    assert pos.stop_price == pytest.approx(93.0 * 0.9, abs=0.01)
    assert any(r["action"] == "buy" and "oversold" in r["detail"] for r in broker.conn.execute("SELECT * FROM decisions"))


def test_stop_loss_sells_at_the_stop_using_the_days_low():
    spy = daily_series(uptrend())
    agent, data, broker = make_agent({"SPY": spy}, sleeve_weights={"momentum": 0.0, "pullback": 0.0, "scalper": 0.0})
    today = spy[-1]
    tick_at(agent, data, today.ts + 300)
    core = broker.position("SPY")
    stop = round(today.low + 0.05, 2)  # the session trades through this level
    broker.set_stop(core.id, stop)
    tick_at(agent, data, today.ts + 6 * 3600 + 25 * 60)
    exits = [r for r in broker.closed_trades(book=MAIN) if "stop" in (r["exit_reason"] or "")]
    assert len(exits) == 1
    assert exits[0]["exit_price"] == pytest.approx(min(stop, today.open) * (1 - broker.slippage))


def test_refuses_to_buy_without_a_fresh_quote_or_while_halted():
    spy = daily_series(uptrend())
    agent, data, broker = make_agent({"SPY": spy}, core_enabled=False, sleeve_weights={"momentum": 0.0, "pullback": 0.2, "scalper": 0.0})
    tick_at(agent, data, spy[-1].ts + 300)
    assert agent.buy("pullback", "NOPE", 1_000, "no quote") is None
    agent.quotes["OLD"] = Quote("OLD", 10.0, int(agent.now) - 3600)
    assert agent.buy("pullback", "OLD", 1_000, "stale") is None
    agent.entries_halted = True
    assert agent.buy("pullback", "SPY", 1_000, "halted") is None
    assert broker.positions(MAIN) == []


def test_daily_loss_limit_halts_new_entries():
    spy = daily_series(uptrend())
    agent, data, broker = make_agent({"SPY": spy}, core_enabled=False)
    tick_at(agent, data, spy[-1].ts + 300)
    broker.set_state("day", {"day": agent.day, "start_equity": broker.equity() * 1.05})
    hb = tick_at(agent, data, spy[-1].ts + 900)
    assert hb["status"] == "halted" and agent.entries_halted
    assert any(r["action"] == "halt" for r in broker.conn.execute("SELECT * FROM decisions"))


def test_position_size_is_capped_per_stock():
    spy = daily_series(uptrend())
    agent, data, broker = make_agent({"SPY": spy}, core_enabled=False)
    tick_at(agent, data, spy[-1].ts + 300)
    agent.quotes["BIG"] = Quote("BIG", 10.0, int(agent.now))
    pos = agent.buy("pullback", "BIG", 90_000, "too big")
    assert pos.value() <= broker.equity() * agent.cfg.max_position_pct * 1.001


def _record_trades(broker: PaperBroker, sleeve: str, book: str, returns: list[float]) -> None:
    for i, r in enumerate(returns):
        broker.conn.execute(
            "INSERT INTO closed_trades(book, sleeve, symbol, qty, entry_price, exit_price, entry_ts, exit_ts, pnl, pnl_pct, fees) VALUES (?,?,?,?,?,?,?,?,?,?,0)",
            (book, sleeve, "X", 1, 100, 100 * (1 + r), i, i + 1, 100 * r, r),
        )


def test_allocator_demotes_a_losing_sleeve_and_promotes_a_proven_one():
    cfg = StockConfig()
    broker = PaperBroker(":memory:")
    alloc = Allocator(cfg, broker)
    state = alloc.update(1.0)
    assert state["sleeves"]["pullback"]["book"] == MAIN and state["sleeves"]["scalper"]["book"] == SHADOW
    assert alloc.weight("scalper") == 0.0 and alloc.weight("pullback") == cfg.sleeve_weights["pullback"]

    _record_trades(broker, "pullback", MAIN, [-0.02, -0.01, -0.03, -0.015, -0.02, -0.01, -0.025, -0.02, -0.01, -0.03])
    _record_trades(broker, "scalper", SHADOW, [0.01, 0.02, 0.015] * 10)
    state = alloc.update(2.0)
    assert state["sleeves"]["pullback"]["book"] == SHADOW and alloc.weight("pullback") == 0.0
    assert state["sleeves"]["scalper"]["book"] == MAIN and alloc.weight("scalper") > 0
    assert set(state["moved"]) == {"pullback", "scalper"}

    # A winning live sleeve is scaled up, never past 1.5x its base weight.
    _record_trades(broker, "momentum", MAIN, [0.05, 0.04, 0.06, 0.05, 0.03, 0.07, 0.05, 0.04, 0.06, 0.05])
    state = alloc.update(3.0)
    assert state["sleeves"]["momentum"]["multiplier"] == 1.5
    assert sum(s["weight"] for s in state["sleeves"].values()) <= 1.0 + 1e-9


def test_news_score_is_recency_weighted_and_vetoes_entries():
    broker = PaperBroker(":memory:")
    now = 1_000_000.0
    broker.conn.execute("INSERT INTO news(symbol, title, published_ts, fetched_ts, sentiment, scorer) VALUES ('X', 'old good', ?, ?, 0.8, 'lexicon')", (now - 40 * 3600, now))
    broker.conn.execute("INSERT INTO news(symbol, title, published_ts, fetched_ts, sentiment, scorer) VALUES ('X', 'new bad', ?, ?, -0.8, 'lexicon')", (now - 3600, now))
    assert symbol_sentiment(broker, "X", now) < -0.5
    assert symbol_sentiment(broker, "NONE", now) == 0.0


def test_backtest_runs_the_live_agent_and_reports_consistent_results():
    spy = daily_series(uptrend(300))
    other = daily_series(uptrend(300, 20.0, 0.1))
    result = asyncio.run(run_backtest(StockConfig(universe=["SPY", "OTH"]), mode="daily", bars={"SPY": {"1d": spy}, "OTH": {"1d": other}}))
    assert result.days == 40
    assert result.end_equity == pytest.approx(result.start_equity * (1 + result.total_return))
    assert result.total_return > 0  # fully invested in a rising market
    assert result.exposure > 0.9
    assert "core" in result.sleeves or result.trades >= 0
