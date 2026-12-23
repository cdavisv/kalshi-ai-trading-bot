"""One review cycle, for the bot loop: review recent paper trades that still need an answer.

Off by default because every review costs two AI calls. Turn it on with
REVIEW_AUTO_ENABLED=true. Reviews stay advisory: this never places or changes a trade.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional, Sequence

from src.review.chatgpt_reviewer import ChatGPTReviewer
from src.review.claude_reviewer import ClaudeReviewer
from src.review.panel import ReviewPanel, provider_status
from src.review.schema import KINDS
from src.review.sources import collect
from src.review.store import ReviewStore

_TRUE = {"1", "true", "yes", "on"}


def auto_review_enabled() -> bool:
    return os.environ.get("REVIEW_AUTO_ENABLED", "").strip().lower() in _TRUE


def _int_env(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


def auto_review_interval_seconds() -> int:
    return _int_env("REVIEW_INTERVAL_MINUTES", 30, 5) * 60


def auto_review_limit() -> int:
    return _int_env("REVIEW_AUTO_LIMIT", 5, 1)


def auto_review_state() -> Dict[str, Any]:
    """What the dashboard shows about automatic reviews."""
    return {
        "enabled": auto_review_enabled(),
        "interval_minutes": auto_review_interval_seconds() // 60,
        "limit": auto_review_limit(),
    }


async def run_review_cycle(
    *,
    reviewers: Optional[Sequence[Any]] = None,
    store: Optional[ReviewStore] = None,
    stock_db: Optional[str] = None,
    kalshi_db: Optional[str] = None,
    limit: Optional[int] = None,
    scan: int = 20,
) -> Dict[str, Any]:
    """Run one cycle and return the panel summary (without the per-trade results)."""
    owns_reviewers = reviewers is None
    owns_store = store is None
    reviewers = list(reviewers) if reviewers is not None else [ClaudeReviewer(), ChatGPTReviewer()]
    store = store if store is not None else ReviewStore(None)
    try:
        store.set_state("auto", auto_review_state())
        subjects = collect(
            stock_db or os.environ.get("STOCKS_DB_PATH", "stock_trading.db"),
            kalshi_db or os.environ.get("DB_PATH", "trading_system.db"),
            limit=scan,
        )
        if not any(r.available for r in reviewers):
            # Nothing can answer: record that, spend nothing, and leave every trade pending.
            store.set_state("providers", provider_status(reviewers))
            store.set_state("kinds", KINDS)
            return {"candidates": len(subjects), "reviewed": 0, "waiting": len(subjects), "reviewers_ready": [], "cost_usd": 0.0}
        panel = ReviewPanel(reviewers, store, max_reviews=limit if limit is not None else auto_review_limit())
        summary = await panel.run(subjects)
        summary.pop("results", None)
        return summary
    finally:
        if owns_store:
            store.close()
        if owns_reviewers:
            for reviewer in reviewers:
                await reviewer.close()
