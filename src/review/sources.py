"""Collect the decisions worth reviewing from the agents' databases (read-only)."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.review.schema import ReviewSubject


def _open_readonly(path: str) -> Optional[sqlite3.Connection]:
    if not os.path.exists(path):
        return None
    conn = sqlite3.connect(f"file:{os.path.abspath(path)}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _json(raw: Any) -> Dict[str, Any]:
    try:
        value = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _epoch(value: Any) -> float:
    """Kalshi tables store ISO strings (some naive local, some UTC); stock tables store epoch seconds."""
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return 0.0


def stock_subjects(db_path: str, limit: int = 20) -> List[ReviewSubject]:
    """The stock agent's most recent buys, including trial (paper-only) ones and politician copies."""
    conn = _open_readonly(db_path)
    if conn is None:
        return []
    try:
        ml_model = None
        try:
            row = conn.execute("SELECT value_json FROM kv WHERE key = 'ml_model'").fetchone()
            ml_model = _json(row["value_json"]) if row else None
            rows = conn.execute(
                "SELECT d.id, d.ts, d.sleeve, d.symbol, d.detail, d.data_json, q.signals_json, q.name "
                "FROM decisions d LEFT JOIN quotes q ON q.symbol = d.symbol "
                "WHERE d.action = 'buy' AND d.sleeve != 'core' ORDER BY d.id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        except sqlite3.Error:
            return []
        subjects = []
        for row in rows:
            data = _json(row["data_json"])
            signals = _json(row["signals_json"])
            kind = "stock_politician" if row["sleeve"] == "congress" else "stock_trade"
            ml_score = data.get("ml_score", signals.get("ml_score"))
            model_output: Dict[str, Any] = {
                "strategy": row["sleeve"],
                "six_month_momentum": signals.get("momentum"),
                "momentum_rank": signals.get("momentum_rank"),
                "rsi_2_day": signals.get("rsi2"),
                "above_long_term_trend": signals.get("above_trend"),
                "news_score_minus1_to_1": data.get("news", signals.get("news")),
                "ml_score_chance_to_beat_index": ml_score,
            }
            if ml_model and ml_model.get("trained"):
                model_output["ml_model_held_out_test"] = {
                    "auc": ml_model.get("auc"),
                    "shows_skill": bool(ml_model.get("has_skill")),
                    "note": "AUC 0.50 is a coin flip. Signals other than the ML score are as of the latest review, not the moment of the buy.",
                }
            subjects.append(ReviewSubject(
                ref=f"stock:decision:{row['id']}",
                kind=kind,
                title=f"{row['symbol']}{' (' + row['name'] + ')' if row['name'] else ''}",
                action=row["detail"],
                reason=str(data.get("reason") or row["detail"].split(" - ", 1)[-1]),
                decided_ts=float(row["ts"]),
                facts={
                    "symbol": row["symbol"], "price": data.get("price"), "dollars": data.get("notional"),
                    "stop_price": data.get("stop"), "account": "real paper money" if data.get("book") == "main" else "trial only (no capital)",
                },
                model_output=model_output,
            ))
        return subjects
    finally:
        conn.close()


def kalshi_subjects(db_path: str, limit: int = 20) -> List[ReviewSubject]:
    """Open Kalshi paper positions, each paired with the model output recorded when it was found."""
    conn = _open_readonly(db_path)
    if conn is None:
        return []
    try:
        try:
            rows = conn.execute(
                "SELECT id, market_id, side, entry_price, quantity, timestamp, rationale, confidence, strategy, live "
                "FROM positions WHERE status = 'open' ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        except sqlite3.Error:
            return []
        subjects = []
        for row in rows:
            decision = None
            try:
                decision = conn.execute(
                    "SELECT title, summary, rationale, edge_pct, limit_price, provider, model, payload_json FROM live_trade_decisions "
                    "WHERE market_ticker = ? AND side = ? ORDER BY id DESC LIMIT 1",
                    (row["market_id"], row["side"]),
                ).fetchone()
            except sqlite3.Error:
                pass
            payload = _json(decision["payload_json"]) if decision else {}
            is_weather = str(row["strategy"] or "").startswith("weather")
            price = float(row["entry_price"] or 0.0)
            quantity = float(row["quantity"] or 0.0)
            model_output: Dict[str, Any] = {"model_win_probability_for_this_side": row["confidence"]}
            for key in ("model_yes_probability", "net_edge", "gross_edge", "quality", "lead_days", "method", "station_verified", "kelly_fraction", "diagnostics"):
                if key in payload:
                    model_output[key] = payload[key]
            if decision and not is_weather:
                model_output.update({"edge": decision["edge_pct"], "ai_provider": decision["provider"], "ai_model": decision["model"], "ai_summary": decision["summary"]})
            title = (decision["title"] if decision and decision["title"] else None) or payload.get("title") or row["market_id"]
            subjects.append(ReviewSubject(
                ref=f"kalshi:position:{row['id']}",
                kind="kalshi_weather" if is_weather else "kalshi_event",
                title=f"{title} [{row['market_id']}]",
                action=f"Bought {quantity:g} {row['side']} contracts at {price * 100:.0f}c (paper)",
                reason=str(row["rationale"] or (decision["rationale"] if decision else "") or ""),
                decided_ts=_epoch(row["timestamp"]),
                facts={
                    "market": row["market_id"], "side": row["side"], "entry_price_dollars": price, "contracts": quantity,
                    "cost_dollars": round(price * quantity, 2), "strategy": row["strategy"],
                    "pays": "each contract pays $1 if this side wins, $0 otherwise",
                },
                model_output=model_output,
            ))
        return subjects
    finally:
        conn.close()


def collect(stock_db: str, kalshi_db: str, limit: int = 20) -> List[ReviewSubject]:
    subjects = stock_subjects(stock_db, limit) + kalshi_subjects(kalshi_db, limit)
    subjects.sort(key=lambda s: s.decided_ts, reverse=True)
    return subjects
