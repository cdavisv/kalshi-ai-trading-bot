"""Follow-the-bots agent: bot detection, who gets followed, and trade copying."""

from __future__ import annotations

import asyncio
import json
import random

import pytest

from src.follow.agent import FollowAgent, FollowConfig, FollowStore, choose_followed
from src.follow.detect import analyze, longest_quiet_hours
from src.follow.polymarket import Book, LeaderboardEntry, Trade, parse_book, parse_leaderboard, parse_resolution, parse_trades

NOW = 1_800_000_000.0


def trade(ts: float, *, wallet="0xbot", side="BUY", token="tok", cond="cond", size=1000.0, price=0.5, tx=None) -> Trade:
    return Trade(wallet, side, token, cond, size, price, int(ts), "Game", "Home", "game", tx or f"tx{ts}-{token}-{side}")


def bot_history(n=500) -> list[Trade]:
    # One trade every 400s around the clock (over two days), always the same size.
    return [trade(NOW - i * 400, cond=f"c{i % 40}", token=f"t{i % 40}", size=250.0) for i in range(n)]


def human_history(n=120) -> list[Trade]:
    rng = random.Random(3)
    out = []
    for day in range(12):
        for k in range(n // 12):
            hour = 14 + rng.random() * 8  # active 14:00-22:00 UTC only
            out.append(trade(NOW - day * 86400 - (NOW % 86400) + hour * 3600 + k, cond=f"c{k}", token=f"t{k}", size=round(rng.uniform(5, 900), 2)))
    return out


class FakeClient:
    def __init__(self):
        self.month: list[LeaderboardEntry] = []
        self.all: list[LeaderboardEntry] = []
        self.histories: dict[str, list[Trade]] = {}
        self.books: dict[str, Book] = {}
        self.resolved: dict[str, float] = {}
        self.error_count = 0
        self.last_error = None

    async def leaderboard(self, period="MONTH", limit=50):
        return self.month if period == "MONTH" else self.all

    async def trades(self, wallet, limit=500):
        return self.histories.get(wallet, [])[:limit]

    async def book(self, token_id):
        return self.books.get(token_id, Book(None, None))

    async def resolution(self, token_id):
        return self.resolved.get(token_id)


def make_agent(cfg: FollowConfig | None = None):
    client = FakeClient()
    store = FollowStore(":memory:", 10_000.0)
    clock = {"now": NOW}
    agent = FollowAgent(cfg or FollowConfig(), client, store, clock=lambda: clock["now"])
    return agent, client, store, clock


def follow_one_bot(client: FakeClient):
    client.month = [LeaderboardEntry("0xbot", "machine", 500_000.0, 5_000_000.0, 1)]
    client.all = [LeaderboardEntry("0xbot", "machine", 2_000_000.0, 9_000_000.0, 1)]
    client.histories["0xbot"] = [t for t in bot_history() if t.ts < NOW - 3600]


# -------------------------------------------------------------- parsing
def test_parsers_tolerate_bad_rows():
    assert parse_leaderboard({"data": [{"user_id": "0xA", "pnl": "12.5", "volume": 100, "user_name": "a", "rank": 1}, {"pnl": 3}]}) == [
        LeaderboardEntry("0xa", "a", 12.5, 100.0, 1)
    ]
    rows = {"data": [
        {"proxy_wallet": "0xA", "side": "BUY", "token_id": "t", "condition_id": "c", "size": 10, "price": 0.4, "timestamp": 5, "title": "T", "outcome": "Yes"},
        {"proxy_wallet": "0xA", "side": "BUY", "token_id": "t", "size": 10, "price": 1.5, "timestamp": 5},
        {"proxy_wallet": "0xA", "side": "HOLD", "token_id": "t", "size": 10, "price": 0.5, "timestamp": 5},
    ]}
    (only,) = parse_trades(rows)
    assert only.usd == pytest.approx(4.0) and only.wallet == "0xa"
    book = parse_book({"bids": [{"price": "0.40", "size": "5"}, {"price": "0.45", "size": "0"}], "asks": [{"price": "0.50", "size": "1"}, {"price": "0.48", "size": "2"}]})
    assert (book.best_bid, book.best_ask) == (0.40, 0.48) and book.mid == pytest.approx(0.44)
    assert parse_book(None).mid is None


def test_parse_resolution_only_settles_closed_markets():
    market = {"closed": False, "clobTokenIds": json.dumps(["a", "b"]), "outcomePrices": json.dumps(["1", "0"])}
    assert parse_resolution([market], "a") is None
    market["closed"] = True
    assert parse_resolution([market], "a") == 1.0 and parse_resolution([market], "b") == 0.0
    assert parse_resolution([market], "zzz") is None
    assert parse_resolution([], "a") is None


# ------------------------------------------------------------- detection
def test_round_the_clock_fixed_size_trading_is_flagged_as_a_bot():
    verdict = analyze(bot_history())
    assert verdict.label == "bot" and verdict.score >= 0.6
    assert verdict.longest_quiet_hours <= 1 and verdict.top_size_share == 1.0
    assert any("around the clock" in r for r in verdict.reasons)


def test_a_person_with_a_sleep_gap_is_not_flagged():
    verdict = analyze(human_history())
    assert verdict.label == "human-like" and verdict.score < 0.4
    assert verdict.longest_quiet_hours >= 12


def test_too_few_trades_is_not_judged():
    verdict = analyze(bot_history(10))
    assert verdict.label == "not enough data" and verdict.score == 0.0


def test_two_sided_accounts_are_labelled_market_makers():
    both_sides = [trade(NOW - i * 60, cond=f"c{i % 10}", token=f"c{i % 10}-{(i // 10) % 2}", size=100.0) for i in range(200)]
    assert analyze(both_sides).style == "market maker"
    assert analyze(bot_history()).style == "directional"


def test_longest_quiet_hours_wraps_midnight():
    stamps = [h * 3600 for h in (2, 3, 4, 5, 6, 7, 8, 9, 10)]  # quiet 11:00 -> 02:00 = 15h
    assert longest_quiet_hours(stamps) == 15
    assert longest_quiet_hours([]) == 24


# ------------------------------------------------------------- selection
def test_follows_the_most_profitable_bots_and_explains_every_rejection():
    cfg = FollowConfig(max_followed=1)
    rows = [
        {"wallet": "human", "pnl_month": 9e6, "volume_month": 1e7, "bot_score": 0.1, "bot_label": "human-like", "style": "directional"},
        {"wallet": "bot_big", "pnl_month": 5e6, "volume_month": 5e7, "bot_score": 0.8, "bot_label": "bot", "style": "directional"},
        {"wallet": "bot_small", "pnl_month": 1e6, "volume_month": 1e7, "bot_score": 0.9, "bot_label": "bot", "style": "directional"},
        {"wallet": "loser", "pnl_month": -1e5, "volume_month": 1e7, "bot_score": 0.9, "bot_label": "bot", "style": "directional"},
        {"wallet": "maker", "pnl_month": 2e6, "volume_month": 1e9, "bot_score": 0.9, "bot_label": "bot", "style": "market maker"},
        {"wallet": "quiet", "pnl_month": 3e6, "volume_month": 1e7, "bot_score": 0.0, "bot_label": "not enough data", "style": "unknown"},
    ]
    reasons = choose_followed(rows, cfg)
    assert reasons["bot_big"].startswith("FOLLOWING")
    assert "outside the top 1" in reasons["bot_small"]
    assert "like a person" in reasons["human"]
    assert "not profitable" in reasons["loser"]
    assert "market maker" in reasons["maker"]
    assert "too few" in reasons["quiet"]


# ---------------------------------------------------------------- copying
def test_copies_a_large_fresh_buy_at_the_offer_and_logs_the_review():
    agent, client, store, clock = make_agent()
    follow_one_bot(client)
    asyncio.run(agent.tick())
    assert store.conn.execute("SELECT followed FROM accounts WHERE wallet='0xbot'").fetchone()["followed"] == 1
    assert store.positions() == []  # nothing made before we started following is copied

    clock["now"] = NOW + 60
    client.histories["0xbot"].insert(0, trade(NOW + 30, token="new", size=2000.0, price=0.40))
    client.books["new"] = Book(0.39, 0.41)
    asyncio.run(agent.tick())
    (pos,) = store.positions()
    assert pos["token_id"] == "new" and pos["avg_price"] == 0.41
    assert pos["qty"] == pytest.approx(round(200 / 0.41, 2))
    assert store.cash == pytest.approx(10_000 - pos["qty"] * 0.41)
    signal = store.conn.execute("SELECT * FROM signals WHERE token_id='new'").fetchone()
    assert signal["decision"] == "copied" and signal["seen_ts"] == NOW + 60 and signal["trade_ts"] == NOW + 30
    assert any("copied" in r["detail"] for r in store.conn.execute("SELECT detail FROM reviews WHERE kind='trade'"))
    # Marked at the bid: a fresh copy shows the spread as an immediate small loss.
    assert store.equity() == pytest.approx(10_000 - pos["qty"] * 0.02)


@pytest.mark.parametrize(
    "kwargs, book, expected",
    [
        ({"size": 100.0, "price": 0.40}, Book(0.39, 0.41), "conviction threshold"),
        ({"size": 2000.0, "price": 0.40}, Book(0.47, 0.48), "not chasing"),
        ({"size": 2000.0, "price": 0.97}, Book(0.96, 0.98), "outside"),
        ({"size": 2000.0, "price": 0.40}, Book(0.39, None), "no offer"),
    ],
)
def test_skips_trades_it_should_not_follow(kwargs, book, expected):
    agent, client, store, clock = make_agent()
    follow_one_bot(client)
    asyncio.run(agent.tick())
    clock["now"] = NOW + 60
    client.histories["0xbot"].insert(0, trade(NOW + 30, token="new", **kwargs))
    client.books["new"] = book
    asyncio.run(agent.tick())
    assert store.positions() == []
    signal = store.conn.execute("SELECT * FROM signals WHERE token_id='new'").fetchone()
    assert signal["decision"] == "skipped" and expected in signal["decision_reason"]


def test_split_fills_are_merged_into_one_decision():
    agent, client, store, clock = make_agent()
    follow_one_bot(client)
    asyncio.run(agent.tick())
    clock["now"] = NOW + 60
    for i in range(4):  # 4 x $100 = $400, above the $250 threshold only when merged
        client.histories["0xbot"].insert(0, trade(NOW + 30 + i, token="new", size=250.0, price=0.40, tx=f"fill{i}"))
    client.books["new"] = Book(0.39, 0.41)
    asyncio.run(agent.tick())
    assert len(store.positions()) == 1
    assert store.conn.execute("SELECT COUNT(*) AS n FROM signals WHERE token_id='new'").fetchone()["n"] == 1


def test_sells_when_the_bot_sells_and_settles_resolved_markets():
    agent, client, store, clock = make_agent()
    follow_one_bot(client)
    asyncio.run(agent.tick())
    clock["now"] = NOW + 60
    client.histories["0xbot"].insert(0, trade(NOW + 30, token="a", size=2000.0, price=0.40))
    client.histories["0xbot"].insert(0, trade(NOW + 31, token="b", size=2000.0, price=0.40))
    client.books["a"] = Book(0.39, 0.41)
    client.books["b"] = Book(0.39, 0.41)
    asyncio.run(agent.tick())
    assert len(store.positions()) == 2

    clock["now"] = NOW + 120
    client.histories["0xbot"].insert(0, trade(NOW + 100, token="a", side="SELL", size=2000.0, price=0.55))
    client.books["a"] = Book(0.54, 0.56)
    client.books["b"] = Book(None, None)  # market closed: no book
    client.resolved["b"] = 1.0
    asyncio.run(agent.tick())
    assert store.positions() == []
    closed = {r["token_id"]: r for r in store.conn.execute("SELECT * FROM closed_trades")}
    assert closed["a"]["exit_price"] == 0.54 and closed["a"]["exit_reason"] == "followed bot sold"
    assert closed["b"]["exit_price"] == 1.0 and closed["b"]["exit_reason"] == "market resolved"
    assert store.equity() == pytest.approx(store.cash)
    assert store.cash > 10_000


def test_a_failed_leaderboard_fetch_keeps_the_current_follow_list():
    agent, client, store, clock = make_agent()
    follow_one_bot(client)
    asyncio.run(agent.tick())
    client.month = []
    clock["now"] = NOW + 4000
    asyncio.run(agent.tick())
    assert store.conn.execute("SELECT followed FROM accounts WHERE wallet='0xbot'").fetchone()["followed"] == 1
    assert any(r["kind"] == "error" for r in store.conn.execute("SELECT kind FROM reviews"))
