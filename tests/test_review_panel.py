"""Claude + ChatGPT review panel: parsing, consensus, fail-closed behaviour, sources."""

import json
import sqlite3
from types import SimpleNamespace

import pytest

from src.review.chatgpt_reviewer import ChatGPTReviewer
from src.review.claude_reviewer import ClaudeReviewer
from src.review.panel import ReviewPanel
from src.review.schema import ReviewSubject, ReviewVerdict, consensus, parse_verdict
from src.review.sources import kalshi_subjects, stock_subjects
from src.review.store import ReviewStore


def _subject(ref="stock:decision:1"):
    return ReviewSubject(ref=ref, kind="stock_trade", title="AAPL", action="Bought 5 AAPL", reason="momentum leader",
                         decided_ts=1_000.0, facts={"price": 100.0}, model_output={"ml_score_chance_to_beat_index": 0.51})


def _reply(verdict="agree", confidence=0.8):
    return json.dumps({"verdict": verdict, "confidence": confidence, "summary": "Looks fine.", "concerns": ["thin evidence"]})


class _FakeReviewer:
    def __init__(self, name, verdict=None, error=None, available=True, raises=False):
        self.name, self.model, self.available = name, f"{name}-model", available
        self._verdict, self._error, self._raises, self.calls = verdict, error, raises, 0

    async def review(self, subject):
        self.calls += 1
        if self._raises:
            raise RuntimeError("boom")
        if self._error or not self.available:
            return ReviewVerdict(reviewer=self.name, model=self.model, error=self._error or "not set up")
        return ReviewVerdict(reviewer=self.name, model=self.model, verdict=self._verdict, confidence=0.7, summary="ok")


def test_parse_verdict_accepts_fenced_json_and_percent_confidence():
    parsed = parse_verdict("```json\n" + _reply("disagree", 85) + "\n```")
    assert parsed["verdict"] == "disagree"
    assert parsed["confidence"] == pytest.approx(0.85)
    assert parsed["concerns"] == ["thin evidence"]


@pytest.mark.parametrize("text", ["", "no json here", '{"verdict": "maybe", "confidence": 0.5}', '{"verdict": "agree", "confidence": "high"}'])
def test_parse_verdict_rejects_unusable_replies(text):
    with pytest.raises(ValueError):
        parse_verdict(text)


def test_consensus_never_counts_a_missing_reviewer_as_agreement():
    agree = ReviewVerdict("claude", "m", verdict="agree", confidence=0.9)
    agree2 = ReviewVerdict("chatgpt", "m", verdict="agree", confidence=0.9)
    failed = ReviewVerdict("chatgpt", "m", error="not set up")
    assert consensus([agree, agree2]) == "verified"
    assert consensus([agree, failed]) == "partial"
    assert consensus([agree]) == "partial"
    assert consensus([failed]) == "pending"
    assert consensus([agree, ReviewVerdict("chatgpt", "m", verdict="disagree", confidence=0.6)]) == "flagged"
    assert consensus([agree, ReviewVerdict("chatgpt", "m", verdict="uncertain", confidence=0.4)]) == "mixed"


async def test_panel_reviews_once_and_retries_failures(tmp_path):
    store = ReviewStore(str(tmp_path / "reviews.db"))
    claude = _FakeReviewer("claude", verdict="agree")
    chatgpt = _FakeReviewer("chatgpt", error="rate limited")
    panel = ReviewPanel([claude, chatgpt], store)

    first = await panel.run([_subject()])
    assert first["reviewed"] == 1
    assert first["results"][0]["consensus"] == "partial"

    chatgpt._error, chatgpt._verdict = None, "agree"
    second = await panel.run([_subject()])
    assert second["results"][0]["consensus"] == "verified"
    assert claude.calls == 1, "an answered review is not paid for twice"
    assert chatgpt.calls == 2, "a failed review is asked again"

    third = await panel.run([_subject()])
    assert third["reviewed"] == 0
    store.close()


async def test_panel_survives_a_crashing_reviewer_and_skips_unconfigured_ones(tmp_path):
    store = ReviewStore(str(tmp_path / "reviews.db"))
    crashing = _FakeReviewer("claude", raises=True)
    absent = _FakeReviewer("chatgpt", available=False)
    summary = await ReviewPanel([crashing, absent], store).run([_subject()])
    verdicts = {v.reviewer: v for v in summary["results"][0]["verdicts"]}
    assert summary["results"][0]["consensus"] == "pending"
    assert "RuntimeError" in verdicts["claude"].error
    assert verdicts["chatgpt"].error == "not set up"
    assert store.get_state("providers")[1]["configured"] is False
    store.close()


async def test_panel_respects_the_per_run_limit(tmp_path):
    store = ReviewStore(str(tmp_path / "reviews.db"))
    reviewer = _FakeReviewer("claude", verdict="agree")
    summary = await ReviewPanel([reviewer], store, max_reviews=2).run([_subject(f"stock:decision:{i}") for i in range(5)])
    assert summary["reviewed"] == 2 and summary["waiting"] == 3 and reviewer.calls == 2
    store.close()


class _FakeMessages:
    def __init__(self, response):
        self.response, self.kwargs = response, None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def _claude_response(text, stop_reason="end_turn"):
    return SimpleNamespace(
        stop_reason=stop_reason, model="claude-opus-5-5",
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=1000, output_tokens=500),
    )


async def test_claude_reviewer_sends_a_structured_request_and_reads_the_verdict():
    messages = _FakeMessages(_claude_response(_reply("agree", 0.9)))
    reviewer = ClaudeReviewer(client=SimpleNamespace(messages=messages), model="claude-opus-5-5")
    verdict = await reviewer.review(_subject())
    assert verdict.answered and verdict.verdict == "agree"
    assert verdict.cost_usd == pytest.approx((1000 * 4.0 + 500 * 20.0) / 1_000_000)
    sent = messages.kwargs
    assert sent["model"] == "claude-opus-5-5"
    assert sent["thinking"] == {"type": "adaptive"}
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert "temperature" not in sent
    assert "AAPL" in sent["messages"][0]["content"]


async def test_claude_reviewer_reports_refusals_and_bad_replies_as_no_answer():
    refused = ClaudeReviewer(client=SimpleNamespace(messages=_FakeMessages(_claude_response("", "refusal"))))
    assert "declined" in (await refused.review(_subject())).error
    garbled = ClaudeReviewer(client=SimpleNamespace(messages=_FakeMessages(_claude_response("I think it is fine"))))
    verdict = await garbled.review(_subject())
    assert not verdict.answered and "could not read" in verdict.error


async def test_claude_reviewer_without_credentials_does_not_call_out(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    reviewer = ClaudeReviewer()
    assert reviewer.available is False
    assert "ANTHROPIC_API_KEY" in (await reviewer.review(_subject())).error


class _FakeRouter:
    def __init__(self, text):
        self.text, self.kwargs = text, None

    async def get_completion(self, **kwargs):
        self.kwargs = kwargs
        return self.text

    def _infer_provider(self, model):
        return "openai"

    def _get_client(self, provider):
        return SimpleNamespace(last_request_metadata=SimpleNamespace(actual_model="openai/gpt-5.4", cost=0.01))


async def test_chatgpt_reviewer_reads_the_verdict_and_fails_closed_on_no_answer():
    router = _FakeRouter(_reply("disagree", 0.7))
    verdict = await ChatGPTReviewer(router=router).review(_subject())
    assert verdict.verdict == "disagree" and verdict.cost_usd == 0.01 and verdict.model == "openai/gpt-5.4"
    assert "momentum leader" in router.kwargs["prompt"]
    empty = await ChatGPTReviewer(router=_FakeRouter(None)).review(_subject())
    assert not empty.answered and "no answer" in empty.error


def test_stock_subjects_pair_each_buy_with_its_model_numbers(tmp_path):
    path = str(tmp_path / "stocks.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE decisions(id INTEGER PRIMARY KEY, ts REAL, sleeve TEXT, symbol TEXT, action TEXT, detail TEXT, data_json TEXT);"
        "CREATE TABLE quotes(symbol TEXT PRIMARY KEY, name TEXT, signals_json TEXT);"
        "CREATE TABLE kv(key TEXT PRIMARY KEY, value_json TEXT);"
    )
    conn.execute("INSERT INTO decisions VALUES (1, 100.0, 'momentum', 'AAPL', 'buy', 'Bought 5 AAPL @ $100 - momentum leader', ?)",
                 (json.dumps({"price": 100.0, "notional": 500.0, "stop": 90.0, "book": "main", "reason": "momentum leader", "ml_score": 0.55}),))
    conn.execute("INSERT INTO decisions VALUES (2, 200.0, 'congress', 'NVDA', 'buy', 'Bought 1 NVDA @ $900 [trial] - copying a disclosed buy', ?)",
                 (json.dumps({"price": 900.0, "notional": 900.0, "stop": None, "book": "shadow"}),))
    conn.execute("INSERT INTO decisions VALUES (3, 300.0, 'core', 'SPY', 'buy', 'Bought SPY', NULL)")
    conn.execute("INSERT INTO decisions VALUES (4, 400.0, 'momentum', 'AAPL', 'sell', 'Sold AAPL', NULL)")
    conn.execute("INSERT INTO quotes VALUES ('AAPL', 'Apple Inc.', ?)", (json.dumps({"momentum": 0.2, "momentum_rank": 1, "rsi2": 60.0}),))
    conn.execute("INSERT INTO kv VALUES ('ml_model', ?)", (json.dumps({"trained": True, "auc": 0.49, "has_skill": False}),))
    conn.commit()
    conn.close()

    subjects = stock_subjects(path)
    assert [s.ref for s in subjects] == ["stock:decision:2", "stock:decision:1"]
    politician, stock = subjects
    assert politician.kind == "stock_politician" and politician.facts["account"].startswith("trial")
    assert stock.kind == "stock_trade" and stock.reason == "momentum leader"
    assert stock.model_output["ml_score_chance_to_beat_index"] == 0.55
    assert stock.model_output["ml_model_held_out_test"]["shows_skill"] is False
    assert "Apple" in stock.title


def test_kalshi_subjects_cover_weather_and_event_positions(tmp_path):
    path = str(tmp_path / "kalshi.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE positions(id INTEGER PRIMARY KEY, market_id TEXT, side TEXT, entry_price REAL, quantity REAL, timestamp TEXT, rationale TEXT, confidence REAL, strategy TEXT, live INTEGER, status TEXT);"
        "CREATE TABLE live_trade_decisions(id INTEGER PRIMARY KEY, market_ticker TEXT, side TEXT, title TEXT, summary TEXT, rationale TEXT, edge_pct REAL, limit_price REAL, provider TEXT, model TEXT, payload_json TEXT);"
    )
    conn.execute("INSERT INTO positions VALUES (1, 'KXHIGHNY-X', 'NO', 0.4, 3, '2026-12-07T10:00:00', 'WEATHER SCAN: edge', 0.8, 'weather_scan', 0, 'open')")
    conn.execute("INSERT INTO positions VALUES (2, 'KXFED-X', 'YES', 0.3, 5, '2026-12-06T10:00:00', 'AI ensemble', 0.6, 'live_trade', 0, 'open')")
    conn.execute("INSERT INTO positions VALUES (3, 'KXOLD-X', 'YES', 0.3, 5, '2026-12-05T10:00:00', 'closed', 0.6, 'live_trade', 0, 'closed')")
    conn.execute("INSERT INTO live_trade_decisions VALUES (1, 'KXHIGHNY-X', 'NO', 'High temp NYC 49-50?', 's', 'r', 0.3, 0.4, NULL, NULL, ?)",
                 (json.dumps({"net_edge": 0.36, "method": "ensemble", "diagnostics": {"sigma": 2.5}}),))
    conn.commit()
    conn.close()

    subjects = kalshi_subjects(path)
    assert [s.kind for s in subjects] == ["kalshi_event", "kalshi_weather"]
    weather = subjects[1]
    assert weather.model_output["net_edge"] == 0.36 and weather.model_output["diagnostics"] == {"sigma": 2.5}
    assert weather.facts["cost_dollars"] == pytest.approx(1.2)
    assert "High temp NYC" in weather.title


def test_sources_return_nothing_for_a_missing_database(tmp_path):
    assert stock_subjects(str(tmp_path / "nope.db")) == []
    assert kalshi_subjects(str(tmp_path / "nope.db")) == []


def _one_buy_stock_db(tmp_path):
    path = str(tmp_path / "stocks_job.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE decisions(id INTEGER PRIMARY KEY, ts REAL, sleeve TEXT, symbol TEXT, action TEXT, detail TEXT, data_json TEXT);"
        "CREATE TABLE quotes(symbol TEXT PRIMARY KEY, name TEXT, signals_json TEXT);"
        "CREATE TABLE kv(key TEXT PRIMARY KEY, value_json TEXT);"
    )
    conn.execute("INSERT INTO decisions VALUES (1, 100.0, 'momentum', 'AAPL', 'buy', 'Bought 5 AAPL', ?)",
                 (json.dumps({"price": 100.0, "notional": 500.0, "book": "main"}),))
    conn.commit()
    conn.close()
    return path


async def test_review_cycle_reviews_new_trades_once(tmp_path):
    from src.review.job import run_review_cycle

    store = ReviewStore(str(tmp_path / "reviews.db"))
    reviewers = [_FakeReviewer("claude", "agree"), _FakeReviewer("chatgpt", "agree")]
    kwargs = dict(reviewers=reviewers, store=store, stock_db=_one_buy_stock_db(tmp_path), kalshi_db=str(tmp_path / "none.db"))
    first = await run_review_cycle(**kwargs)
    second = await run_review_cycle(**kwargs)
    assert first["reviewed"] == 1 and "results" not in first
    assert second["reviewed"] == 0
    assert [r.calls for r in reviewers] == [1, 1]
    store.close()


async def test_review_cycle_spends_nothing_when_no_reviewer_is_set_up(tmp_path):
    from src.review.job import run_review_cycle

    store = ReviewStore(str(tmp_path / "reviews.db"))
    reviewers = [_FakeReviewer("claude", available=False), _FakeReviewer("chatgpt", available=False)]
    summary = await run_review_cycle(reviewers=reviewers, store=store, stock_db=_one_buy_stock_db(tmp_path), kalshi_db=str(tmp_path / "none.db"))
    assert summary["reviewed"] == 0 and summary["waiting"] == 1
    assert [r.calls for r in reviewers] == [0, 0]
    store.close()


def test_auto_review_is_off_unless_switched_on(monkeypatch):
    from src.review import job

    monkeypatch.delenv("REVIEW_AUTO_ENABLED", raising=False)
    assert job.auto_review_enabled() is False
    monkeypatch.setenv("REVIEW_AUTO_ENABLED", "true")
    monkeypatch.setenv("REVIEW_INTERVAL_MINUTES", "1")
    monkeypatch.setenv("REVIEW_AUTO_LIMIT", "junk")
    assert job.auto_review_enabled() is True
    assert job.auto_review_interval_seconds() == 300
    assert job.auto_review_limit() == 5
