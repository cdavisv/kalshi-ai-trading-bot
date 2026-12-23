"""Command line for the Claude + ChatGPT review panel.

    python cli.py review status         # which reviewers are set up, and the latest reviews
    python cli.py review run            # review recent paper trades that have no review yet
    python cli.py review run --dry-run  # list what would be sent, without calling any AI

Reviews are advisory and paper-only: this command never places or changes a trade.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from datetime import datetime
from typing import List, Optional

from dotenv import load_dotenv

from src.review.chatgpt_reviewer import ChatGPTReviewer
from src.review.claude_reviewer import ClaudeReviewer
from src.review.job import auto_review_state
from src.review.panel import ReviewPanel, provider_status
from src.review.schema import KINDS, consensus
from src.review.sources import collect
from src.review.store import ReviewStore, default_db_path

CONSENSUS_WORDS = {
    "verified": "VERIFIED (both agree)",
    "flagged": "FLAGGED (a reviewer disagrees)",
    "mixed": "MIXED (a reviewer is unsure)",
    "partial": "PARTIAL (one reviewer only)",
    "pending": "PENDING (no answer yet)",
}


def _stock_db() -> str:
    return os.environ.get("STOCKS_DB_PATH", "stock_trading.db")


def _kalshi_db() -> str:
    return os.environ.get("DB_PATH", "trading_system.db")


def _print_providers(reviewers) -> None:
    for item in provider_status(reviewers):
        state = "ready" if item["configured"] else f"not set up - {item['setup']}"
        print(f"  {item['label']:<8} {item['model']:<22} {state}")


def _print_review(title: str, kind: str, verdicts) -> None:
    print(f"\n  [{KINDS.get(kind, {}).get('label', kind)}] {title}")
    print(f"    {CONSENSUS_WORDS[consensus(verdicts)]}")
    for v in verdicts:
        if v.error:
            print(f"    {v.reviewer:<8} no answer: {v.error}")
            continue
        print(f"    {v.reviewer:<8} {v.verdict} ({(v.confidence or 0) * 100:.0f}% sure) - {v.summary}")
        for concern in v.concerns:
            print(f"             ! {concern}")


async def _run(args: argparse.Namespace) -> int:
    reviewers = [ClaudeReviewer(), ChatGPTReviewer()]
    subjects = collect(_stock_db(), _kalshi_db(), limit=args.scan)
    store = ReviewStore(args.db)
    try:
        store.set_state("auto", auto_review_state())
        print("Reviewers:")
        _print_providers(reviewers)
        if args.dry_run:
            store.set_state("providers", provider_status(reviewers))
            store.set_state("kinds", KINDS)
            done = [store.answered(r.name) for r in reviewers if r.available]
            print(f"\n{len(subjects)} recent paper trades found. Nothing is sent in a dry run.")
            for s in subjects[: args.limit]:
                mark = "reviewed" if done and all(s.ref in d for d in done) else "needs review"
                print(f"  {datetime.fromtimestamp(s.decided_ts).strftime('%m-%d %H:%M')}  [{KINDS[s.kind]['label']}] {s.title} - {mark}")
            return 0
        if not any(r.available for r in reviewers):
            store.set_state("providers", provider_status(reviewers))
            store.set_state("kinds", KINDS)
            print("\nNo reviewer is set up, so nothing was reviewed.")
            return 1
        panel = ReviewPanel(reviewers, store, max_reviews=args.limit)
        summary = await panel.run(subjects)
        for item in summary["results"]:
            _print_review(item["subject"].title, item["subject"].kind, item["verdicts"])
        print(f"\nReviewed {summary['reviewed']} of {summary['candidates']} recent paper trades"
              f"{'; ' + str(summary['waiting']) + ' still waiting (raise --limit)' if summary['waiting'] else ''}."
              f" Approximate AI cost ${summary['cost_usd']:.4f}.")
        return 0
    finally:
        store.close()
        for reviewer in reviewers:
            await reviewer.close()


def _status(args: argparse.Namespace) -> int:
    reviewers = [ClaudeReviewer(), ChatGPTReviewer()]
    store = ReviewStore(args.db)
    try:
        store.set_state("providers", provider_status(reviewers))
        store.set_state("kinds", KINDS)
        store.set_state("auto", auto_review_state())
        auto = auto_review_state()
        print(f"Agent review panel ({store.path})")
        print("  Automatic reviews: " + (f"on, every {auto['interval_minutes']} min, up to {auto['limit']} trades" if auto["enabled"] else "off (set REVIEW_AUTO_ENABLED=true)"))
        _print_providers(reviewers)
        rows = store.recent(args.limit)
        if not rows:
            print("\nNo reviews yet. Run: python cli.py review run")
            return 0
        for row in rows:
            _print_review(row["title"], row["kind"], row["verdicts"])
        return 0
    finally:
        store.close()


def build_parser(prog: str = "python cli.py review") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description="Second-opinion review of paper trades by Claude and ChatGPT")
    parser.add_argument("--db", default=None, help=f"Review database (default: {default_db_path()})")
    sub = parser.add_subparsers(dest="review_command", required=True)
    run = sub.add_parser("run", help="Review recent paper trades that have no review yet")
    run.add_argument("--limit", type=int, default=5, help="Most trades to review in this run (default 5; each costs two AI calls)")
    run.add_argument("--scan", type=int, default=20, help="How many recent trades per agent to consider")
    run.add_argument("--dry-run", action="store_true", help="List what would be reviewed without calling any AI")
    status = sub.add_parser("status", help="Show which reviewers are set up and the latest reviews")
    status.add_argument("--limit", type=int, default=10)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    load_dotenv()
    args = build_parser().parse_args(argv)
    if args.review_command == "run":
        return asyncio.run(_run(args))
    return _status(args)


if __name__ == "__main__":
    raise SystemExit(main())
