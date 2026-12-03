"""Decide whether an account trades like a bot, from its public trade history.

There is no "is a bot" flag anywhere; this is inference from behaviour, and the
evidence behind each verdict is kept so it can be shown and second-guessed:

* trade rate       - hundreds of trades a day is not a person clicking
* no sleep         - people leave a multi-hour quiet gap every day; bots do not
* reaction speed   - a typical gap of seconds between trades
* repeated sizes   - the same order size again and again

It also labels the *style*, because that decides whether copying makes sense:
a market maker earns the spread by quoting both sides (its fills are not
directional opinions and cannot be copied), while a directional bot takes a
side and holds it.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Sequence

from src.follow.polymarket import Trade

MIN_TRADES = 50


@dataclass
class BotVerdict:
    score: float  # 0 (human-like) .. 1 (clearly automated)
    label: str  # "bot" | "likely bot" | "human-like" | "not enough data"
    style: str  # "market maker" | "directional" | "unknown"
    trades: int
    trades_per_day: float
    longest_quiet_hours: int
    median_gap_seconds: float
    top_size_share: float
    two_sided_share: float
    markets: int
    reasons: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _ramp(value: float, low: float, high: float) -> float:
    """0 at ``low``, 1 at ``high``, linear between (works for high < low too)."""
    if high == low:
        return 0.0
    return max(0.0, min(1.0, (value - low) / (high - low)))


def longest_quiet_hours(timestamps: Sequence[int]) -> int:
    """Longest run of consecutive UTC hours-of-day in which the account never traded."""
    active = {(ts // 3600) % 24 for ts in timestamps}
    if not active:
        return 24
    best = run = 0
    for hour in list(range(24)) * 2:  # doubled to handle the wrap past midnight
        if hour in active:
            run = 0
        else:
            run += 1
            best = max(best, run)
    return min(best, 24)


def analyze(trades: Sequence[Trade]) -> BotVerdict:
    n = len(trades)
    if n < MIN_TRADES:
        return BotVerdict(0.0, "not enough data", "unknown", n, 0.0, 24, 0.0, 0.0, 0.0, len({t.condition_id for t in trades}),
                          [f"only {n} recent trades - need {MIN_TRADES} to judge"])
    stamps = sorted(t.ts for t in trades)
    span_days = max((stamps[-1] - stamps[0]) / 86400.0, 1.0 / 24.0)
    per_day = n / span_days
    gaps = [b - a for a, b in zip(stamps, stamps[1:]) if b > a]
    median_gap = statistics.median(gaps) if gaps else 0.0
    quiet = longest_quiet_hours(stamps) if span_days >= 2.0 else 24
    sizes = Counter(round(t.size, 2) for t in trades)
    top_size_share = sizes.most_common(1)[0][1] / n

    by_market: Dict[str, set] = {}
    for t in trades:
        by_market.setdefault(t.condition_id, set()).add((t.token_id, t.side))
    two_sided = sum(1 for legs in by_market.values() if len({tok for tok, _ in legs}) > 1 or len({side for _, side in legs}) > 1)
    two_sided_share = two_sided / len(by_market)

    rate_score = _ramp(math.log10(max(per_day, 1.0)), math.log10(20), math.log10(300))
    sleep_score = _ramp(quiet, 6, 1) if span_days >= 2.0 else 0.0
    speed_score = _ramp(math.log10(max(median_gap, 1.0)), math.log10(600), math.log10(10))
    size_score = _ramp(top_size_share, 0.08, 0.30)
    score = 0.35 * rate_score + 0.30 * sleep_score + 0.20 * speed_score + 0.15 * size_score

    reasons = []
    if rate_score > 0.5:
        reasons.append(f"{per_day:,.0f} trades a day")
    if sleep_score > 0.5:
        reasons.append(f"never quiet for more than {quiet}h - trades around the clock")
    elif span_days >= 2.0:
        reasons.append(f"goes quiet {quiet}h a day, like a person sleeping")
    if speed_score > 0.5:
        reasons.append(f"typically {median_gap:.0f}s between trades")
    if size_score > 0.5:
        reasons.append(f"{top_size_share:.0%} of orders are the exact same size")
    if not reasons:
        reasons.append(f"{per_day:,.0f} trades a day at a human pace")

    label = "bot" if score >= 0.6 else "likely bot" if score >= 0.4 else "human-like"
    style = "market maker" if two_sided_share >= 0.4 else "directional"
    if style == "market maker":
        reasons.append(f"trades both sides in {two_sided_share:.0%} of its markets (earning the spread, not betting on outcomes)")
    return BotVerdict(round(score, 3), label, style, n, round(per_day, 1), quiet, round(median_gap, 1),
                      round(top_size_share, 3), round(two_sided_share, 3), len(by_market), reasons)
