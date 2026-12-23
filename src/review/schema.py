"""Shared shapes for the review panel: what is reviewed and what a reviewer returns."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence

VERDICTS = ("agree", "disagree", "uncertain")

# What each trade type is called on screen, and which model produced its numbers.
KINDS: Dict[str, Dict[str, str]] = {
    "stock_trade": {"label": "Stock trade", "model": "Rule-based strategy (trend, pullback or opening-range) with the stock ML score alongside"},
    "stock_politician": {"label": "Politician copy trade", "model": "Disclosed-trade tracker with the stock ML score alongside"},
    "kalshi_weather": {"label": "Kalshi weather", "model": "Weather ensemble forecast blended with the ML station model"},
    "kalshi_event": {"label": "Kalshi event", "model": "AI ensemble forecast, market-prior calibration and the outcome meta-model"},
}

VERDICT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "confidence": {"type": "number"},
        "summary": {"type": "string"},
        "concerns": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "confidence", "summary", "concerns"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You are an independent reviewer on a paper-trading desk. Automated agents trade stocks and Kalshi prediction markets with simulated money, and each trade is sent to you after the agent has decided. Your review is shown to the desk's owner next to the trade so they can see whether a second, independent reader finds the decision sound. You do not place or cancel trades.

You are given the trade, the agent's stated reason, and the numbers its model produced. Judge whether the decision follows from that evidence:
- Does the stated reason actually support this trade, on this side, at this price?
- Are the model's numbers internally consistent (probabilities, edge, price, stop)?
- Is something important missing or implausible, such as an edge that is too large to be real, a price of one or two cents that suggests an empty order book, a stale forecast, or a model the notes say has no demonstrated skill?

Work only from what you are given. You cannot look anything up, so do not cite outside facts, current prices or news you were not shown. If the evidence is too thin to judge, say so with the verdict "uncertain" instead of guessing.

Reply with a JSON object and nothing else:
{"verdict": "agree" | "disagree" | "uncertain", "confidence": number from 0 to 1, "summary": "two or three plain sentences for a non-specialist", "concerns": ["short specific concern", ...]}
"agree" means the decision is reasonable given the evidence. "disagree" means you would not have made it. "confidence" is how sure you are of your verdict. Leave "concerns" empty when you have none."""


@dataclass
class ReviewSubject:
    """One decision to review."""

    ref: str                    # stable id, e.g. "stock:decision:12"
    kind: str                   # key of KINDS
    title: str                  # one line a person can read
    action: str                 # what the agent did, in words
    reason: str                 # the agent's stated reason
    decided_ts: float           # epoch seconds
    facts: Dict[str, Any] = field(default_factory=dict)         # prices, sizes, stops
    model_output: Dict[str, Any] = field(default_factory=dict)  # what the model said

    def to_prompt(self) -> str:
        kind = KINDS.get(self.kind, {"label": self.kind, "model": "unknown"})
        return "\n".join([
            f"Trade type: {kind['label']}",
            f"Model behind it: {kind['model']}",
            f"Trade: {self.title}",
            f"What the agent did: {self.action}",
            f"Agent's reason: {self.reason or 'none recorded'}",
            "Facts:",
            json.dumps(self.facts, indent=2, sort_keys=True, default=str),
            "Model output:",
            json.dumps(self.model_output, indent=2, sort_keys=True, default=str),
        ])

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ReviewVerdict:
    """One reviewer's answer. ``error`` set means the reviewer could not answer."""

    reviewer: str               # "claude" or "chatgpt"
    model: str
    verdict: Optional[str] = None
    confidence: Optional[float] = None
    summary: str = ""
    concerns: List[str] = field(default_factory=list)
    cost_usd: Optional[float] = None
    latency_ms: Optional[int] = None
    error: Optional[str] = None

    @property
    def answered(self) -> bool:
        return self.error is None and self.verdict in VERDICTS


def parse_verdict(text: Optional[str]) -> Dict[str, Any]:
    """Pull the verdict object out of a model reply. Raises ValueError when it is not usable."""
    if not text or not text.strip():
        raise ValueError("empty reply")
    raw = text.strip()
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        raise ValueError("reply was not JSON")
    try:
        payload = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise ValueError(f"reply was not valid JSON: {exc.msg}") from exc
    if not isinstance(payload, dict):
        raise ValueError("reply was not a JSON object")
    verdict = str(payload.get("verdict", "")).strip().lower()
    if verdict not in VERDICTS:
        raise ValueError(f"unknown verdict {payload.get('verdict')!r}")
    try:
        confidence = float(payload.get("confidence"))
    except (TypeError, ValueError) as exc:
        raise ValueError("confidence was not a number") from exc
    if confidence > 1.0 and confidence <= 100.0:
        confidence /= 100.0
    confidence = max(0.0, min(1.0, confidence))
    concerns = payload.get("concerns") or []
    if not isinstance(concerns, list):
        concerns = [concerns]
    return {
        "verdict": verdict,
        "confidence": confidence,
        "summary": str(payload.get("summary") or "").strip(),
        "concerns": [str(item).strip() for item in concerns if str(item).strip()][:8],
    }


def consensus(verdicts: Sequence[ReviewVerdict]) -> str:
    """Combine reviewers' answers.

    ``verified``  every reviewer answered and all agree (needs at least two).
    ``flagged``   at least one reviewer disagrees.
    ``mixed``     nobody disagrees, but someone is uncertain.
    ``partial``   only one reviewer answered, and it agreed.
    ``pending``   nobody answered.

    A reviewer that failed or is not set up never counts as agreement.
    """
    answered = [v for v in verdicts if v.answered]
    if not answered:
        return "pending"
    if any(v.verdict == "disagree" for v in answered):
        return "flagged"
    if any(v.verdict == "uncertain" for v in answered):
        return "mixed"
    if len(answered) >= 2 and len(answered) == len(verdicts):
        return "verified"
    return "partial"
