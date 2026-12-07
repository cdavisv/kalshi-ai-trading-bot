"""SQLite store for reviews. A separate small file so the dashboard can read it without touching the trading databases."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from typing import Any, Dict, List, Optional, Set

from src.review.schema import ReviewSubject, ReviewVerdict

SCHEMA = """
CREATE TABLE IF NOT EXISTS subjects (
    ref TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    decided_ts REAL NOT NULL,
    subject_json TEXT NOT NULL,
    first_reviewed_ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS verdicts (
    ref TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    model TEXT NOT NULL,
    verdict TEXT,
    confidence REAL,
    summary TEXT NOT NULL DEFAULT '',
    concerns_json TEXT NOT NULL DEFAULT '[]',
    cost_usd REAL,
    latency_ms INTEGER,
    error TEXT,
    created_ts REAL NOT NULL,
    PRIMARY KEY (ref, reviewer)
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_ts REAL NOT NULL
);
"""


def default_db_path() -> str:
    return os.environ.get("REVIEW_DB_PATH", "agent_reviews.db")


class ReviewStore:
    def __init__(self, path: Optional[str] = None):
        self.path = path or default_db_path()
        self.conn = sqlite3.connect(self.path, timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def answered(self, reviewer: str) -> Set[str]:
        """Refs this reviewer has already given a real answer for (failures are retried)."""
        rows = self.conn.execute("SELECT ref FROM verdicts WHERE reviewer = ? AND error IS NULL", (reviewer,)).fetchall()
        return {row["ref"] for row in rows}

    def save(self, subject: ReviewSubject, verdict: ReviewVerdict, now: Optional[float] = None) -> None:
        ts = now if now is not None else time.time()
        self.conn.execute(
            "INSERT INTO subjects(ref, kind, title, action, reason, decided_ts, subject_json, first_reviewed_ts) VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(ref) DO UPDATE SET kind=excluded.kind, title=excluded.title, action=excluded.action, reason=excluded.reason, "
            "decided_ts=excluded.decided_ts, subject_json=excluded.subject_json",
            (subject.ref, subject.kind, subject.title, subject.action, subject.reason, subject.decided_ts,
             json.dumps(subject.to_dict(), default=str), ts),
        )
        self.conn.execute(
            "INSERT INTO verdicts(ref, reviewer, model, verdict, confidence, summary, concerns_json, cost_usd, latency_ms, error, created_ts) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(ref, reviewer) DO UPDATE SET model=excluded.model, verdict=excluded.verdict, confidence=excluded.confidence, "
            "summary=excluded.summary, concerns_json=excluded.concerns_json, cost_usd=excluded.cost_usd, latency_ms=excluded.latency_ms, "
            "error=excluded.error, created_ts=excluded.created_ts",
            (subject.ref, verdict.reviewer, verdict.model, verdict.verdict, verdict.confidence, verdict.summary,
             json.dumps(verdict.concerns), verdict.cost_usd, verdict.latency_ms, verdict.error, ts),
        )
        self.conn.commit()

    def verdicts(self, ref: str) -> List[ReviewVerdict]:
        rows = self.conn.execute("SELECT * FROM verdicts WHERE ref = ? ORDER BY reviewer", (ref,)).fetchall()
        return [
            ReviewVerdict(
                reviewer=row["reviewer"], model=row["model"], verdict=row["verdict"], confidence=row["confidence"],
                summary=row["summary"], concerns=json.loads(row["concerns_json"] or "[]"), cost_usd=row["cost_usd"],
                latency_ms=row["latency_ms"], error=row["error"],
            )
            for row in rows
        ]

    def recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM subjects ORDER BY decided_ts DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) | {"verdicts": self.verdicts(row["ref"])} for row in rows]

    def set_state(self, key: str, value: Any, now: Optional[float] = None) -> None:
        self.conn.execute(
            "INSERT INTO kv(key, value_json, updated_ts) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_ts=excluded.updated_ts",
            (key, json.dumps(value, default=str), now if now is not None else time.time()),
        )
        self.conn.commit()

    def get_state(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value_json FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value_json"]) if row else default

    def close(self) -> None:
        self.conn.close()
