"""Command line for the stock paper-trading agent.

    python -m src.stocks run            # trade (paper) in real time until stopped
    python -m src.stocks status         # account, positions, sleeve weights
    python -m src.stocks backtest       # replay the agent over history
    python -m src.stocks reset          # wipe the paper account and start over
    python -m src.stocks politicians    # politicians' disclosed stock trades

Also reachable as ``python cli.py stocks <command>``.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from datetime import datetime
from typing import List, Optional

from src.ml import stock_model
from src.stocks.agent import StockAgent, StockConfig
from src.stocks.broker import MAIN, SHADOW, PaperBroker, default_db_path
from src.stocks.congress import CongressTracker, describe_value, utc_day
from src.stocks.data import YahooMarketData, is_market_open, next_market_open, to_ny
from src.stocks.news import NewsFeed


async def run_live(cfg: StockConfig, *, db_path: Optional[str] = None, max_ticks: Optional[int] = None, with_news: bool = True, with_congress: bool = True) -> None:
    """Tick the agent on the wall clock. Paper only: no order ever leaves this process."""
    broker = PaperBroker(db_path, starting_cash=cfg.starting_cash)
    data = YahooMarketData()
    news = NewsFeed(broker) if with_news else None
    congress = CongressTracker(broker) if with_congress and cfg.cg_enabled else None
    agent = StockAgent(cfg, data, broker, news_feed=news, congress_feed=congress, mode="paper")
    print(f"Stock agent started (paper). Universe {len(cfg.universe)} symbols, equity ${broker.equity():,.2f}, db {broker.db_path}")
    ticks = 0
    try:
        while max_ticks is None or ticks < max_ticks:
            started = time.time()
            try:
                hb = await agent.tick()
                stamp = to_ny(hb["ts"]).strftime("%Y-%m-%d %H:%M:%S ET")
                if hb["status"] == "market_closed":
                    opens = to_ny(next_market_open(hb["ts"])).strftime("%a %H:%M ET")
                    print(f"[{stamp}] market closed - next open {opens}; equity ${hb['equity']:,.2f}")
                else:
                    print(f"[{stamp}] {hb['status']}: equity ${hb['equity']:,.2f}, {len(broker.positions(MAIN))} positions")
            except Exception as exc:  # keep the loop alive; surface the error in the heartbeat
                broker.set_state("heartbeat", {"ts": time.time(), "status": "error", "mode": "paper", "error": f"{type(exc).__name__}: {exc}"})
                broker.commit()
                print(f"tick failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                break
            idle = cfg.tick_seconds if is_market_open(time.time()) else max(cfg.tick_seconds, 120.0)
            await asyncio.sleep(max(1.0, idle - (time.time() - started)))
    finally:
        if news is not None:
            await news.close()
        if congress is not None:
            await congress.close()
        await data.close()
        broker.close()


async def politicians_command(args: argparse.Namespace) -> int:
    """Sync and show politicians' disclosed stock trades."""
    broker = PaperBroker(args.db)
    tracker = CongressTracker(broker)
    data = None
    try:
        if args.follow:
            try:
                print("Following:", ", ".join(tracker.follow(args.follow)))
            except ValueError as exc:
                print(exc)
                return 1
        if args.unfollow:
            try:
                print("Following:", ", ".join(tracker.unfollow(args.unfollow)) or "nobody")
            except ValueError as exc:
                print(exc)
                return 1
        if not args.no_sync:
            status = await tracker.sync(pages=args.pages)
            if status["error"]:
                print(f"Could not reach the disclosure feed: {status['error']}", file=sys.stderr)
            else:
                print(f"Synced: {status['new_trades']} new trades, {status['total_trades']} stored.")
        if args.score:
            data = YahooMarketData()
            print(f"Scored {await tracker.score(data)} disclosed buys against the market.")
        followed = tracker.followed_ids()
        members = {m["politician_id"]: m for m in tracker.members()}
        print("\nFollowed politicians")
        for pid, why in followed.items():
            m = members.get(pid)
            if not m:
                print(f"  {pid}: no trades stored yet ({why})")
                continue
            record = (
                f"{m['scored_buys']} buys scored, {m['avg_excess_return']:+.1%} vs market since disclosure"
                if m["scored_buys"] else "buys not scored yet (run with --score)"
            )
            print(f"  {m['politician']} ({m['party'][:1].upper()}-{m['state']}, {m['chamber']}): {m['trades']} trades, {record} - {why}")
        where, params = "", []
        if args.name:
            where, params = "WHERE LOWER(politician) LIKE ?", [f"%{args.name.lower()}%"]
        rows = broker.conn.execute(
            f"SELECT * FROM congress_trades {where} ORDER BY published_ts DESC LIMIT ?", (*params, args.limit)
        ).fetchall()
        print(f"\nLatest disclosures{' for ' + args.name if args.name else ''}")
        for r in rows:
            star = "*" if r["politician_id"] in followed else " "
            print(f" {star} published {utc_day(r['published_ts'])}  {r['politician'][:22]:22s} {r['side']:8s} {(r['symbol'] or r['issuer'] or '?')[:14]:14s} {describe_value(r['value']):>18s}  traded {r['tx_date']}")
        if not rows:
            print("  none stored yet")
        return 0
    finally:
        if data is not None:
            await data.close()
        await tracker.close()
        broker.close()


def print_status(db_path: Optional[str] = None) -> None:
    broker = PaperBroker(db_path)
    try:
        equity, start = broker.equity(), broker.starting_cash
        hb = broker.get_state("heartbeat") or {}
        print(f"Stock paper account ({broker.db_path})")
        print(f"  Equity ${equity:,.2f}  ({equity / start - 1:+.2%} on ${start:,.0f})   cash ${broker.cash:,.2f}")
        if hb:
            age = time.time() - hb.get("ts", 0)
            print(f"  Agent: {hb.get('status')} - last tick {age / 60:.0f} min ago")
        else:
            print("  Agent has not run yet. Start it with: python -m src.stocks run")
        alloc = (broker.get_state("allocator") or {}).get("sleeves", {})
        for name, s in alloc.items():
            print(f"  sleeve {name:9s} {s['weight']:5.0%} [{s['book']}]  {s['note']}")
        for book in (MAIN, SHADOW):
            for p in broker.positions(book):
                px = p.last_price or p.avg_price
                print(f"  {book:6s} {p.sleeve:9s} {p.symbol:6s} {p.qty:10.4f} @ {p.avg_price:9.2f}  now {px:9.2f}  {px / p.avg_price - 1:+.2%}")
        rows = broker.closed_trades(book=MAIN, limit=100000)
        if rows:
            wins = sum(1 for r in rows if r["pnl"] > 0)
            print(f"  Closed trades {len(rows)}  win rate {wins / len(rows):.0%}  realized ${sum(r['pnl'] for r in rows):+,.2f}")
        for row in broker.conn.execute("SELECT ts, sleeve, detail FROM decisions ORDER BY id DESC LIMIT 8"):
            print(f"    {datetime.fromtimestamp(row['ts']).strftime('%m-%d %H:%M')} [{row['sleeve']}] {row['detail']}")
    finally:
        broker.close()


def print_ml_status(model) -> None:
    info = stock_model.describe(model)
    if not info["trained"]:
        print("Stock ML model: not trained yet. Run: python cli.py stocks ml train")
        return
    trained = datetime.fromtimestamp(info["trained_ts"]).strftime("%Y-%m-%d %H:%M")
    print(f"Stock ML model (trained {trained}, {info['rows']:,} examples from {info['symbols']} symbols)")
    print(f"  Predicts: chance a stock beats SPY over the next {info['horizon_days']} trading days")
    if info.get("auc") is None:
        print("  Not enough history for a held-out test; treat the score as unproven.")
        return
    print(f"  Held-out test ({info['test_rows']:,} examples the model never saw):")
    print(f"    AUC {info['auc']:.3f} (0.50 is a coin flip)")
    print(f"    Top-scored fifth beat SPY {info['top_quintile_hit_rate'] * 100:.1f}% of the time (all stocks: {info['base_rate'] * 100:.1f}%)")
    print(f"    Top fifth averaged {info['top_quintile_excess'] * 100:+.2f}% vs SPY; bottom fifth {info['bottom_quintile_excess'] * 100:+.2f}%")
    print("  Verdict: " + ("shows a small edge on held-out data" if info["has_skill"] else "no reliable edge on held-out data; shown for reference only"))
    print("  The score is advisory: it is recorded with each review and buy, and does not place trades.")


def ml_command(cfg: StockConfig, command: str) -> int:
    if command == "status":
        print_ml_status(stock_model.StockMLModel.load())
        return 0
    from src.stocks.data import download_history

    print(f"Downloading 10 years of daily prices for {len(cfg.universe)} symbols...")
    bars = asyncio.run(download_history(cfg.universe, "1d", "10y"))
    history = {sym: [(b.ts, b.close) for b in rows] for sym, rows in bars.items()}
    model = stock_model.train(history, cfg.core_symbol)
    if model is None:
        print("Not enough price history to train.")
        return 1
    model.save()
    stock_model.reset_model_cache()
    print_ml_status(model)
    return 0


def build_parser(prog: str = "python -m src.stocks") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description="Stock paper-trading agent")
    parser.add_argument("--db", default=None, help=f"SQLite path (default: {default_db_path()})")
    sub = parser.add_subparsers(dest="stocks_command", required=True)
    run = sub.add_parser("run", help="Trade (paper) in real time")
    run.add_argument("--ticks", type=int, default=None, help="Stop after N ticks (default: run until stopped)")
    run.add_argument("--no-news", action="store_true", help="Do not poll headlines")
    run.add_argument("--no-congress", action="store_true", help="Do not poll politicians' disclosed trades")
    pol = sub.add_parser("politicians", help="Politicians' disclosed stock trades (Nancy Pelosi and others)")
    pol.add_argument("--name", default=None, help="Only show trades by politicians whose name contains this")
    pol.add_argument("--follow", default=None, help="Add a politician (name or bioguide id) to the follow list")
    pol.add_argument("--unfollow", default=None, help="Remove a politician from the follow list")
    pol.add_argument("--limit", type=int, default=25, help="How many trades to list")
    pol.add_argument("--pages", type=int, default=None, help="Pages of 100 trades to download (default: catch up)")
    pol.add_argument("--no-sync", action="store_true", help="Show what is stored without downloading")
    pol.add_argument("--score", action="store_true", help="Measure each disclosed buy against the market")
    sub.add_parser("status", help="Show the paper account")
    ml = sub.add_parser("ml", help="Stock ML score: train it or show how it tested")
    ml.add_argument("ml_command", choices=["train", "status"])
    bt = sub.add_parser("backtest", help="Replay the agent over history")
    bt.add_argument("--mode", choices=["daily", "intraday"], default="daily")
    bt.add_argument("--save", default=None, help="Write the simulated account to this SQLite file (for the dashboard)")
    reset = sub.add_parser("reset", help="Wipe the paper account")
    reset.add_argument("--yes", action="store_true", help="Confirm the wipe")
    reset.add_argument("--cash", type=float, default=None, help="Starting cash for the new account")
    return parser


def run_command(args: argparse.Namespace) -> int:
    cfg = StockConfig.from_env()
    command = args.stocks_command
    if command == "run":
        try:
            asyncio.run(run_live(cfg, db_path=args.db, max_ticks=args.ticks, with_news=not args.no_news, with_congress=not args.no_congress))
        except KeyboardInterrupt:
            print("stopped")
        return 0
    if command == "status":
        print_status(args.db)
        return 0
    if command == "ml":
        return ml_command(cfg, args.ml_command)
    if command == "politicians":
        return asyncio.run(politicians_command(args))
    if command == "backtest":
        from src.stocks.backtest import run_backtest

        result = asyncio.run(run_backtest(cfg, mode=args.mode, db_path=args.save or ":memory:"))
        print(result.summary())
        print("  Note: the default universe was picked with hindsight, so treat outperformance of the benchmark as optimistic.")
        return 0
    if command == "reset":
        if not args.yes:
            print("This deletes all stock paper positions, trades and history. Re-run with --yes to confirm.")
            return 1
        broker = PaperBroker(args.db, starting_cash=cfg.starting_cash)
        broker.reset(args.cash or cfg.starting_cash)
        print(f"Stock paper account reset to ${broker.cash:,.2f}")
        broker.close()
        return 0
    return 2


def main(argv: Optional[List[str]] = None) -> int:
    return run_command(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
