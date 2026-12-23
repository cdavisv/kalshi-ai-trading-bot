"""Claude as a trade reviewer, through the official Anthropic SDK."""

from __future__ import annotations

import os
import time
from typing import Any, Optional

from src.review.schema import SYSTEM_PROMPT, VERDICT_SCHEMA, ReviewSubject, ReviewVerdict, parse_verdict

DEFAULT_MODEL = "claude-opus-5-5"
# Dollars per million tokens (input, output), used only to show an approximate cost.
PRICING = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}


def claude_model() -> str:
    return os.environ.get("REVIEW_CLAUDE_MODEL", "").strip() or DEFAULT_MODEL


def claude_configured() -> bool:
    """True when the SDK has a credential to use (the value itself is never read here)."""
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip() or os.environ.get("ANTHROPIC_AUTH_TOKEN", "").strip())


class ClaudeReviewer:
    name = "claude"

    def __init__(self, client: Any = None, model: Optional[str] = None, effort: Optional[str] = None):
        self.model = model or claude_model()
        self.effort = effort or os.environ.get("REVIEW_CLAUDE_EFFORT", "").strip() or "medium"
        self._client = client

    @property
    def available(self) -> bool:
        return self._client is not None or claude_configured()

    def _get_client(self) -> Any:
        if self._client is None:
            import anthropic

            # Credentials come from the environment (ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN).
            self._client = anthropic.AsyncAnthropic()
        return self._client

    async def review(self, subject: ReviewSubject) -> ReviewVerdict:
        if not self.available:
            return ReviewVerdict(reviewer=self.name, model=self.model, error="Claude is not set up: add ANTHROPIC_API_KEY to .env")
        import anthropic

        started = time.monotonic()
        try:
            response = await self._get_client().messages.create(
                model=self.model,
                max_tokens=16000,
                system=SYSTEM_PROMPT,
                thinking={"type": "adaptive"},
                output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": VERDICT_SCHEMA}},
                messages=[{"role": "user", "content": subject.to_prompt()}],
            )
        except anthropic.AuthenticationError:
            return self._failed("Claude rejected the API key", started)
        except anthropic.PermissionDeniedError:
            return self._failed("the API key is not allowed to use this Claude model", started)
        except anthropic.NotFoundError:
            return self._failed(f"Claude model {self.model} was not found", started)
        except anthropic.RateLimitError:
            return self._failed("Claude is rate limited; try again later", started)
        except anthropic.APIStatusError as exc:
            return self._failed(f"Claude returned an error ({exc.status_code})", started)
        except anthropic.APIConnectionError:
            return self._failed("could not reach Claude", started)

        latency = int((time.monotonic() - started) * 1000)
        if response.stop_reason == "refusal":
            return ReviewVerdict(reviewer=self.name, model=self.model, latency_ms=latency, error="Claude declined to review this trade")
        if response.stop_reason == "max_tokens":
            return ReviewVerdict(reviewer=self.name, model=self.model, latency_ms=latency, error="Claude's reply was cut off")
        text = "".join(block.text for block in response.content if block.type == "text")
        try:
            parsed = parse_verdict(text)
        except ValueError as exc:
            return ReviewVerdict(reviewer=self.name, model=self.model, latency_ms=latency, error=f"could not read Claude's reply: {exc}")
        return ReviewVerdict(reviewer=self.name, model=response.model or self.model, latency_ms=latency, cost_usd=self._cost(response.usage), **parsed)

    def _failed(self, message: str, started: float) -> ReviewVerdict:
        return ReviewVerdict(reviewer=self.name, model=self.model, latency_ms=int((time.monotonic() - started) * 1000), error=message)

    def _cost(self, usage: Any) -> Optional[float]:
        rates = PRICING.get(self.model)
        if rates is None or usage is None:
            return None
        tokens_in = float(getattr(usage, "input_tokens", 0) or 0)
        tokens_out = float(getattr(usage, "output_tokens", 0) or 0)
        return round((tokens_in * rates[0] + tokens_out * rates[1]) / 1_000_000.0, 6)

    async def close(self) -> None:
        if self._client is not None and hasattr(self._client, "close"):
            await self._client.close()
