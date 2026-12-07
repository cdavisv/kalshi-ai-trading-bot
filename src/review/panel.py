"""Run the reviewers over collected decisions and record what they say."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Sequence

from src.review.schema import KINDS, ReviewSubject, ReviewVerdict, consensus
from src.review.store import ReviewStore


def provider_status(reviewers: Sequence[Any]) -> List[Dict[str, Any]]:
    labels = {"claude": "Claude", "chatgpt": "ChatGPT"}
    setup = {"claude": "Add ANTHROPIC_API_KEY to .env", "chatgpt": "Sign in with codex login, or add OPENAI_API_KEY to .env"}
    return [
        {
            "reviewer": r.name, "label": labels.get(r.name, r.name), "model": r.model,
            "configured": bool(r.available), "setup": None if r.available else setup.get(r.name),
        }
        for r in reviewers
    ]


class ReviewPanel:
    """Asks every reviewer about each subject it has not answered yet.

    A reviewer that is not set up, fails, or returns something unreadable is
    recorded as an error and is asked again on the next run. It never counts
    as agreement.
    """

    def __init__(self, reviewers: Sequence[Any], store: ReviewStore, *, max_reviews: int = 10):
        self.reviewers = list(reviewers)
        self.store = store
        self.max_reviews = max_reviews

    async def run(self, subjects: Sequence[ReviewSubject], *, now: Optional[float] = None) -> Dict[str, Any]:
        """Review up to ``max_reviews`` subjects that still need an answer. Returns a summary."""
        ts = now if now is not None else time.time()
        self.store.set_state("providers", provider_status(self.reviewers), ts)
        active = [r for r in self.reviewers if r.available]
        done = {r.name: self.store.answered(r.name) for r in active}
        todo = [s for s in subjects if any(s.ref not in done[r.name] for r in active)][: self.max_reviews]
        results: List[Dict[str, Any]] = []
        for subject in todo:
            asked = [r for r in active if subject.ref not in done[r.name]]
            answers = await asyncio.gather(*(self._ask(r, subject) for r in asked))
            for verdict in answers:
                self.store.save(subject, verdict, ts)
            for reviewer in self.reviewers:
                if not reviewer.available:
                    self.store.save(subject, await reviewer.review(subject), ts)
            verdicts = self.store.verdicts(subject.ref)
            results.append({"subject": subject, "verdicts": verdicts, "consensus": consensus(verdicts)})
        summary = {
            "ts": ts,
            "candidates": len(subjects),
            "reviewed": len(results),
            "waiting": max(0, len([s for s in subjects if any(s.ref not in done[r.name] for r in active)]) - len(results)) if active else len(subjects),
            "reviewers_ready": [r.name for r in active],
            "cost_usd": round(sum(v.cost_usd or 0.0 for item in results for v in item["verdicts"]), 4),
        }
        self.store.set_state("last_run", summary, ts)
        self.store.set_state("kinds", KINDS, ts)
        return summary | {"results": results}

    @staticmethod
    async def _ask(reviewer: Any, subject: ReviewSubject) -> ReviewVerdict:
        try:
            return await reviewer.review(subject)
        except Exception as exc:  # one reviewer failing must not lose the other's answer
            return ReviewVerdict(reviewer=reviewer.name, model=getattr(reviewer, "model", "unknown"), error=f"review failed: {type(exc).__name__}")
