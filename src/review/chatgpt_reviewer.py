"""ChatGPT as a trade reviewer, through the project's existing model router.

The router already knows the two ways this project reaches ChatGPT models: the
Codex CLI signed in with a ChatGPT plan (no API billing) and the OpenAI API
key. Going through it keeps review calls inside the same daily spend limit
and cost log as the rest of the bot.
"""

from __future__ import annotations

import os
import time
from typing import Any, Optional

from src.review.schema import SYSTEM_PROMPT, ReviewSubject, ReviewVerdict, parse_verdict

CODEX_MODEL = "codex/gpt-5.4"
API_MODEL = "openai/gpt-5.4"


def codex_ready() -> bool:
    """True when the Codex CLI is installed and signed in with a ChatGPT plan."""
    try:
        from src.clients.codex_client import is_codex_authenticated, resolve_codex_cli_path

        path = resolve_codex_cli_path()
        return bool(path and is_codex_authenticated(path))
    except Exception:
        return False


def openai_key_present() -> bool:
    """True when an OpenAI key is present (the value itself is never read here)."""
    return bool(os.environ.get("OPENAI_API_KEY", "").strip())


def chatgpt_model() -> str:
    override = os.environ.get("REVIEW_CHATGPT_MODEL", "").strip()
    if override:
        return override
    return CODEX_MODEL if codex_ready() else API_MODEL


def chatgpt_configured() -> bool:
    return codex_ready() or openai_key_present()


class ChatGPTReviewer:
    name = "chatgpt"

    def __init__(self, router: Any = None, model: Optional[str] = None):
        self._router = router
        self._configured = router is not None or chatgpt_configured()
        self.model = model or (chatgpt_model() if router is None else API_MODEL)

    @property
    def available(self) -> bool:
        return self._configured

    def _get_router(self) -> Any:
        if self._router is None:
            from src.clients.model_router import ModelRouter

            self._router = ModelRouter()
        return self._router

    async def review(self, subject: ReviewSubject) -> ReviewVerdict:
        if not self.available:
            return ReviewVerdict(reviewer=self.name, model=self.model, error="ChatGPT is not set up: sign in with `codex login` or add OPENAI_API_KEY to .env")
        started = time.monotonic()
        try:
            router = self._get_router()
            text = await router.get_completion(
                prompt=f"{SYSTEM_PROMPT}\n\n---\n\n{subject.to_prompt()}",
                model=self.model,
                max_tokens=2000,
                strategy="agent_review",
                query_type="trade_review",
                role="reviewer",
                market_id=subject.ref,
                response_format={"type": "json_object"},
            )
        except Exception as exc:  # provider-specific errors; none may stop the panel
            return ReviewVerdict(reviewer=self.name, model=self.model, latency_ms=int((time.monotonic() - started) * 1000), error=f"ChatGPT request failed: {type(exc).__name__}")
        latency = int((time.monotonic() - started) * 1000)
        if text is None:
            return ReviewVerdict(
                reviewer=self.name, model=self.model, latency_ms=latency,
                error="ChatGPT gave no answer (the request failed, the account is out of credits, or the daily AI budget is used up)",
            )
        try:
            parsed = parse_verdict(text)
        except ValueError as exc:
            return ReviewVerdict(reviewer=self.name, model=self.model, latency_ms=latency, error=f"could not read ChatGPT's reply: {exc}")
        used_model, cost = self.model, None
        try:
            meta = router._get_client(router._infer_provider(self.model)).last_request_metadata
            used_model = getattr(meta, "actual_model", None) or self.model
            cost = getattr(meta, "cost", None)
        except Exception:
            pass
        return ReviewVerdict(reviewer=self.name, model=str(used_model), latency_ms=latency, cost_usd=float(cost) if cost is not None else None, **parsed)

    async def close(self) -> None:
        if self._router is not None and hasattr(self._router, "close"):
            await self._router.close()
