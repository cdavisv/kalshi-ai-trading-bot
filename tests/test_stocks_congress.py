"""Politician trade tracker: parsing, polling, scoring and the trial sleeve."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import List, Optional, Tuple

from src.stocks import congress as cg
from src.stocks.broker import MAIN, SHADOW, PaperBroker
from src.stocks.data import NY
from tests.test_stocks_agent import daily_series, make_agent, session_open, tick_at, uptrend

DAY = datetime(2026, 11, 13)
NOW = float(session_open(DAY))


def raw_trade(tx_id: int, *, pid: str = "P000197", last: str = "Pelosi", first: str = "Nancy", ticker: Optional[str] = "NVDA:US",
              side: str = "buy", value: float = 750_000, pub: str = "2026-11-12T14:00:00Z", asset_type: str = "stock") -> dict:
    return {
        "_txId": tx_id, "_politicianId": pid, "pubDate": pub, "filingDate": pub[:10], "txDate": "2026-10-20", "txType": side,
        "owner": "spouse", "chamber": "house", "price": 100.0, "value": value, "reportingGap": 23,
        "filingURL": f"https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2026/{tx_id}.pdf",
        "asset": {"assetType": asset_type, "assetTicker": ticker},
        "issuer": {"issuerName": "Some Issuer Inc", "issuerTicker": ticker},
        "politician": {"_stateId": "ca", "chamber": "house", "firstName": first, "lastName": last, "nickname": None, "party": "democrat"},
    }


class FakeClient:
    def __init__(self, pages: List[List[dict]], *, fail: bool = False):
        self.pages, self.fail, self.calls = pages, fail, []

    async def fetch_trades(self, *, page: int = 1, page_size: int = 100, politician_id: Optional[str] = None) -> Tuple[list, int]:
        self.calls.append((page, politician_id))
        if self.fail:
            raise RuntimeError("feed down")
        rows = self.pages[page - 1] if page <= len(self.pages) else []
        if politician_id:
            rows = [r for r in rows if r["_politicianId"] == politician_id]
        return [t for t in (cg.parse_trade(r) for r in rows) if t], len(self.pages)

    async def close(self) -> None:
        pass


def tracker_with(pages: List[List[dict]], **kwargs) -> Tuple[cg.CongressTracker, PaperBroker]:
    broker = PaperBroker(":memory:")
    return cg.CongressTracker(broker, client=FakeClient(pages), **kwargs), broker


def test_parse_trade_normalizes_symbol_and_skips_untradable_assets():
    trade = cg.parse_trade(raw_trade(1))
    assert (trade.politician, trade.symbol, trade.side, trade.value, trade.state) == ("Nancy Pelosi", "NVDA", "buy", 750_000, "CA")
    assert trade.published_ts == datetime(2026, 11, 12, 14, 0).replace(tzinfo=__import__("datetime").timezone.utc).timestamp()
    assert cg.parse_trade(raw_trade(2, ticker="BRK/B:US")).symbol == "BRK-B"
    assert cg.parse_trade(raw_trade(3, ticker=None)).symbol is None
    assert cg.parse_trade(raw_trade(4, ticker="NVDA:US", asset_type="stock-option")).symbol is None  # options are not shares
    assert cg.parse_trade(raw_trade(5, ticker="SAP:GR")).symbol is None
    assert cg.parse_trade({"bad": 1}) is None


def test_sync_stores_once_and_logs_new_disclosures_from_followed_members():
    tracker, broker = tracker_with([[raw_trade(1), raw_trade(2, pid="X000001", last="Other", first="Some")]])
    first = asyncio.run(tracker.sync(NOW))
    assert first["new_trades"] == 2 and first["error"] is None
    assert "P000197" in first["followed"]
    # The first sync is a backfill: old disclosures are not announced as news.
    assert broker.conn.execute("SELECT COUNT(*) FROM decisions WHERE sleeve='congress'").fetchone()[0] == 0

    tracker.client.pages = [[raw_trade(3, ticker="AAPL:US", pub="2026-11-13T15:00:00Z"), raw_trade(1)]]
    second = asyncio.run(tracker.sync(NOW + 3600))
    assert second["new_trades"] == 1 and second["total_trades"] == 3
    rows = broker.conn.execute("SELECT detail, symbol FROM decisions WHERE sleeve='congress'").fetchall()
    assert len(rows) == 1 and rows[0]["symbol"] == "AAPL" and "Nancy Pelosi disclosed a buy of AAPL" in rows[0]["detail"]


def test_sync_failure_keeps_old_data_and_reports_the_error():
    tracker, broker = tracker_with([[raw_trade(1)]])
    asyncio.run(tracker.sync(NOW))
    tracker.client.fail = True
    status = asyncio.run(tracker.sync(NOW + 3600))
    assert "feed down" in status["error"] and status["total_trades"] == 1 and status["last_success_ts"] == NOW


def test_refresh_only_polls_when_due():
    tracker, _ = tracker_with([[raw_trade(1)]], poll_seconds=1800)
    assert asyncio.run(tracker.refresh(NOW)) is not None
    assert asyncio.run(tracker.refresh(NOW + 60)) is None
    assert asyncio.run(tracker.refresh(NOW + 1900)) is not None


def test_follow_and_unfollow_by_name():
    tracker, _ = tracker_with([[raw_trade(1), raw_trade(2, pid="X000001", last="Other", first="Some")]])
    asyncio.run(tracker.sync(NOW))
    assert set(tracker.followed_ids()) == {"P000197"}
    tracker.follow("other")
    assert set(tracker.followed_ids()) == {"P000197", "X000001"}
    tracker.unfollow("Pelosi")
    assert set(tracker.followed_ids()) == {"X000001"}


def test_score_measures_buys_from_the_first_close_after_disclosure():
    tracker, broker = tracker_with([[raw_trade(1, ticker="UP:US"), raw_trade(2, ticker="FLAT:US")]])
    pub = float(session_open(datetime(2026, 10, 1)))
    asyncio.run(tracker.sync(NOW))
    broker.conn.execute("UPDATE congress_trades SET published_ts=?", (pub,))

    class Data:
        async def get_bars(self, symbol, interval, lookback):
            flat = [100.0] * 60
            return daily_series({"UP": [100.0 + i for i in range(60)], "FLAT": flat, "SPY": flat}[symbol], end=DAY)

    assert asyncio.run(tracker.score(Data(), NOW)) == 2
    rets = {r["symbol"]: r["excess_return"] for r in broker.conn.execute("SELECT symbol, excess_return FROM congress_trades")}
    assert rets["FLAT"] == 0.0 and rets["UP"] > 0.15
    member = tracker.members()[0]
    assert member["scored_buys"] == 2 and member["avg_excess_return"] > 0


def _agent_with_disclosure(pub_ts: float, **overrides):
    closes = uptrend()
    agent, data, broker = make_agent(
        {"SPY": daily_series(closes), "NVDA": daily_series(closes)}, core_enabled=False, sleeve_weights={"congress": 0.05}, **overrides,
    )
    tracker = cg.CongressTracker(broker, client=FakeClient([[raw_trade(1)]]))
    asyncio.run(tracker.sync(pub_ts))
    broker.conn.execute("UPDATE congress_trades SET published_ts=?", (pub_ts,))
    broker.commit()
    return agent, data, broker, tracker


def test_congress_sleeve_copies_a_fresh_followed_buy_on_trial_only():
    at = session_open(DAY) + 30 * 60  # 10:00 ET
    agent, data, broker, _ = _agent_with_disclosure(at - 86400.0)
    tick_at(agent, data, at)
    pos = broker.position("NVDA", SHADOW)
    assert pos is not None and pos.sleeve == "congress" and pos.meta["politician"] == "Nancy Pelosi"
    assert broker.position("NVDA", MAIN) is None  # no real money until the sleeve proves itself
    assert "Nancy Pelosi disclosed buying about $750K" in pos.entry_reason
    assert pos.stop_price is not None

    # The same disclosure is never bought twice.
    broker.sell("NVDA", pos.last_price, at + 60, book=SHADOW)
    tick_at(agent, data, at + 20 * 60)
    assert broker.position("NVDA", SHADOW) is None


def test_congress_sleeve_ignores_stale_small_and_unfollowed_disclosures():
    at = session_open(DAY) + 30 * 60
    agent, data, broker, _ = _agent_with_disclosure(at - 30 * 86400.0)  # a month old
    tick_at(agent, data, at)
    assert broker.positions(SHADOW) == []

    agent, data, broker, _ = _agent_with_disclosure(at - 86400.0, cg_min_value=1_000_000.0)
    tick_at(agent, data, at)
    assert broker.positions(SHADOW) == []

    agent, data, broker, tracker = _agent_with_disclosure(at - 86400.0)
    tracker.unfollow("Pelosi")
    asyncio.run(tracker.sync(at - 100))
    tick_at(agent, data, at)
    assert broker.positions(SHADOW) == []


def test_congress_sleeve_sells_when_the_politician_discloses_a_sale():
    at = session_open(DAY) + 30 * 60
    agent, data, broker, tracker = _agent_with_disclosure(at - 86400.0)
    tick_at(agent, data, at)
    assert broker.position("NVDA", SHADOW) is not None
    tracker.client.pages = [[raw_trade(9, side="sell", pub=datetime.fromtimestamp(at + 600, NY).astimezone(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))]]
    asyncio.run(tracker.sync(at + 900))
    tick_at(agent, data, at + 20 * 60)
    assert broker.position("NVDA", SHADOW) is None
    closed = broker.closed_trades(book=SHADOW, sleeve="congress")
    assert len(closed) == 1 and "disclosed selling" in closed[0]["exit_reason"]


def test_agent_without_disclosure_data_is_unaffected():
    closes = uptrend()
    agent, data, broker = make_agent({"SPY": daily_series(closes)}, core_enabled=False)
    hb = tick_at(agent, data, session_open(DAY) + 30 * 60)
    assert hb["status"] == "trading" and broker.positions(SHADOW) == []
    assert not any(r["action"] == "error" for r in broker.conn.execute("SELECT action FROM decisions"))
