"""Second-opinion review of paper trades by Claude and ChatGPT.

The trading agents decide; this package asks two independent AI reviewers to
check each decision against the same facts and records what they said. Reviews
are advisory: nothing here places, changes or cancels a trade.
"""

from src.review.schema import ReviewSubject, ReviewVerdict, consensus

__all__ = ["ReviewSubject", "ReviewVerdict", "consensus"]
