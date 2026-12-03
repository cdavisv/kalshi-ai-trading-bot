"""Command line for the follow-the-bots agent (paper only).

    python -m src.follow run       # review accounts and paper-copy the best bots
    python -m src.follow status    # who is followed, positions, recent reviews
    python -m src.follow reset --yes

Also reachable as ``python cli.py follow <command>``.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from datetime import datetime
from typing import List, Optional

from src.follow.agent import FollowAgent, FollowConfig, FollowStore, default_db_path
from src.follow.polymarket import PolymarketClient


async def run_live(cfg: FollowConfig, *, db_path: Optional[str] = None, max_ticks: Optional[int] = None) -> None:
    store = FollowStore(db_path, cfg.starting_cash)
    client = PolymarketClient()
    agent = FollowAgent(cfg, client, store)
    print(f"Follow agent started (paper). Equity ${store.equity():,.2f}, db {store.db_path}")
    ticks = 0
    try:
        while max_ticks is None or ticks < max_ticks:
            started = time.time()
            try:
                hb = await agent.tick()
                following = store.conn.execute("SELECT COUNT(*) AS n FROM accounts WHERE followed=1").fetchone()["n"]
                print(f"[{datetime.now():%H:%M:%S}] following {following} bots, {hb['new_trades']} new trades reviewed, "
                      f"{len(store.positions())} positions, equity ${hb['equity']:,.2f}")
            except Exception as exc:
                store.set_state("heartbeat", {"ts": time.time(), "status": "error", "error": f"{type(exc).__name__}: {exc}"}, time.time())
                store.conn.commit()
                print(f"tick failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                break
            await asyncio.sleep(max(1.0, cfg.tick_seconds - (time.time() - started)))
    finally:
        await client.close()
        store.close()


def print_status(db_path: Optional[str] = None) -> None:
    store = FollowStore(db_path)
    try:
        equity, start = store.equity(), store.starting_cash
        print(f"Follow paper account ({store.db_path})")
        print(f"  Equity ${equity:,.2f} ({equity / start - 1:+.2%} on ${start:,.0f})   cash ${store.cash:,.2f}")
        last = store.get_state("last_review")
        if last:
            print(f"  Accounts last reviewed {datetime.fromtimestamp(last['ts']):%Y-%m-%d %H:%M}: {last['reviewed']} reviewed, {last['bots']} bot-like, following {last['following']}")
        else:
            print("  No review yet. Start it with: python -m src.follow run")
        for r in store.conn.execute("SELECT * FROM accounts ORDER BY followed DESC, pnl_month DESC LIMIT 15"):
            mark = "*" if r["followed"] else " "
            print(f"  {mark} {(r['name'] or '')[:22]:22s} month ${r['pnl_month'] or 0:>12,.0f}  bot {r['bot_score'] or 0:.2f} {r['bot_label'] or '':12s} {r['style'] or '':12s}")
        for r in store.positions():
            px = r["last_price"] if r["last_price"] is not None else r["avg_price"]
            print(f"    holding {r['qty']:g} \"{r['outcome']}\" in {(r['title'] or '')[:40]} @ {r['avg_price']:.3f} now {px:.3f}")
        for r in store.conn.execute("SELECT ts, detail FROM reviews WHERE kind IN ('trade','summary') ORDER BY id DESC LIMIT 8"):
            print(f"    {datetime.fromtimestamp(r['ts']):%m-%d %H:%M} {r['detail'][:150]}")
    finally:
        store.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m src.follow", description="Follow the most profitable bots (paper)")
    parser.add_argument("--db", default=None, help=f"SQLite path (default: {default_db_path()})")
    sub = parser.add_subparsers(dest="follow_command", required=True)
    run = sub.add_parser("run", help="Review accounts and paper-copy the best bots")
    run.add_argument("--ticks", type=int, default=None)
    sub.add_parser("status", help="Show followed accounts, positions and recent reviews")
    reset = sub.add_parser("reset", help="Wipe the follow paper account")
    reset.add_argument("--yes", action="store_true")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = FollowConfig()
    if args.follow_command == "run":
        try:
            asyncio.run(run_live(cfg, db_path=args.db, max_ticks=args.ticks))
        except KeyboardInterrupt:
            print("stopped")
        return 0
    if args.follow_command == "status":
        print_status(args.db)
        return 0
    if args.follow_command == "reset":
        if not args.yes:
            print("This deletes the follow agent's paper positions and history. Re-run with --yes to confirm.")
            return 1
        store = FollowStore(args.db, cfg.starting_cash)
        store.reset(cfg.starting_cash)
        store.close()
        print("Follow paper account reset")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
