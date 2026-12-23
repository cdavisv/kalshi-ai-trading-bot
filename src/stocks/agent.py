"""The stock paper-trading agent.

One ``tick()`` is one decision cycle. The same code runs live (wall clock,
Yahoo data) and in replay (simulated clock, historical bars), so a backtest
exercises exactly what trades live.

Capital is split across *sleeves* - independent strategies that each own their
positions:

``core``      The market itself: whatever the active sleeves are not using
              sits in the benchmark ETF while the market is above its 200-day
              average, and in cash when it is below. Most of a stock account's
              long-run return is simply being invested; the core makes sure
              idle capital earns it and steps aside in downtrends.
``momentum``  Weekly cross-sectional momentum: hold the strongest names that
              are in an uptrend, cut exposure when the market is below its
              200-day average, trail a volatility stop.
``pullback``  Short-term mean reversion: near the close, buy uptrending names
              that are deeply oversold (RSI-2) and sell the bounce.
``scalper``   Intraday opening-range breakout on unusual volume. Research on
              real 5-minute data showed no edge after costs, so it starts in
              the zero-capital *shadow* book and only earns real capital if
              its own track record proves otherwise.
``congress``  Copies fresh stock purchases disclosed by followed members of
              Congress (see ``congress.py``). Disclosures lag the trade by
              days to weeks, so this also starts in the shadow book.

The ``Allocator`` re-weights sleeves from their realized results and promotes
or demotes shadow sleeves; that is how the agent "keeps improving" without
curve-fitting.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from src.ml import stock_model
from src.stocks import congress as cg
from src.stocks import indicators as ind
from src.stocks.broker import MAIN, SHADOW, OrderRejected, PaperBroker, Position
from src.stocks.data import Bar, MarketData, Quote, is_market_open, session_bounds, to_ny
from src.stocks.news import symbol_sentiment

DEFAULT_UNIVERSE = (
    "SPY QQQ IWM DIA XLK XLF XLE XLV SMH TLT GLD "
    "AAPL MSFT NVDA AMZN GOOGL META TSLA AMD AVGO NFLX JPM BAC XOM CVX UNH LLY COST WMT HD "
    "CRM ORCL ADBE INTC MU PLTR COIN UBER DIS BA"
).split()
BENCHMARK = "SPY"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


@dataclass
class StockConfig:
    universe: List[str] = field(default_factory=lambda: list(DEFAULT_UNIVERSE))
    starting_cash: float = 100_000.0
    tick_seconds: float = 60.0
    # Target share of equity per sleeve before the allocator's adjustments.
    sleeve_weights: Dict[str, float] = field(default_factory=lambda: {"momentum": 0.15, "pullback": 0.20, "scalper": 0.05, "congress": 0.05})
    # Core: residual capital rides the benchmark ETF while the market trends up.
    core_enabled: bool = True
    core_symbol: str = BENCHMARK
    target_exposure: float = 0.97
    core_rebalance_band: float = 0.03
    # Share of the core kept when the market is below its 200-day average.
    core_risk_off_scale: float = 1.0
    shadow_sleeves: List[str] = field(default_factory=lambda: ["scalper", "congress"])
    max_position_pct: float = 0.12
    cash_buffer_pct: float = 0.005
    min_order_notional: float = 50.0
    daily_loss_halt_pct: float = 0.03
    max_quote_age_seconds: float = 300.0
    news_veto_below: float = -0.45
    # momentum sleeve
    mom_lookback: int = 126
    mom_skip: int = 21
    mom_top_k: int = 5
    mom_keep_rank: int = 8  # hysteresis: keep a holding while it ranks this high
    mom_trend_sma: int = 100
    mom_atr_stop_mult: float = 4.0
    regime_sma: int = 200
    regime_off_scale: float = 0.5
    regime_band: float = 0.01  # hysteresis around the 200-day average
    # pullback sleeve
    pb_rsi_entry: float = 10.0
    pb_rsi_exit: float = 65.0
    pb_max_positions: int = 5
    pb_max_hold_days: int = 7
    pb_stop_pct: float = 0.10
    pb_trend_sma: int = 200
    # scalper sleeve
    sc_range_bars: int = 6  # 5m bars => 30 minute opening range
    sc_min_relvol: float = 1.5
    sc_max_positions: int = 3
    # congress sleeve (copies followed politicians' disclosed buys)
    cg_enabled: bool = True
    cg_min_value: float = 15_000.0   # ignore the smallest disclosure bracket
    cg_max_age_days: float = 7.0     # only act on disclosures this fresh
    cg_max_positions: int = 8
    cg_hold_days: float = 90.0
    cg_stop_pct: float = 0.15
    # allocator
    alloc_window_trades: int = 40
    alloc_min_trades: int = 10
    promote_min_trades: int = 30
    promote_t_stat: float = 1.5
    demote_t_stat: float = -1.0

    @classmethod
    def from_env(cls) -> "StockConfig":
        cfg = cls()
        raw = os.environ.get("STOCKS_UNIVERSE", "").replace(",", " ").split()
        if raw:
            cfg.universe = [s.upper() for s in raw]
        if BENCHMARK not in cfg.universe:
            cfg.universe.insert(0, BENCHMARK)
        cfg.starting_cash = _env_float("STOCKS_STARTING_CASH", cfg.starting_cash)
        cfg.tick_seconds = max(5.0, _env_float("STOCKS_TICK_SECONDS", cfg.tick_seconds))
        cfg.max_position_pct = _env_float("STOCKS_MAX_POSITION_PCT", cfg.max_position_pct)
        cfg.daily_loss_halt_pct = _env_float("STOCKS_DAILY_LOSS_HALT_PCT", cfg.daily_loss_halt_pct)
        return cfg


class Allocator:
    """Turns each sleeve's realized results into its capital share.

    A sleeve's base weight is scaled by ``clamp(1 + 0.25 * t, 0.5, 1.5)`` where
    ``t`` is the t-statistic of its last N closed-trade returns, so a sleeve
    that is working gets up to 1.5x and one that is fading is cut toward half.
    Any sleeve whose record turns clearly negative is demoted to the shadow
    book (no real capital), and a shadow sleeve is promoted only once its
    shadow record is statistically positive.
    """

    STATE_KEY = "allocator"

    def __init__(self, cfg: StockConfig, broker: PaperBroker):
        self.cfg, self.broker = cfg, broker

    def state(self) -> Dict[str, Any]:
        return self.broker.get_state(self.STATE_KEY, {}) or {}

    def _recent_returns(self, sleeve: str, book: str) -> List[float]:
        rows = self.broker.closed_trades(book=book, sleeve=sleeve, limit=self.cfg.alloc_window_trades)
        return [float(r["pnl_pct"]) for r in rows]

    def update(self, now: float) -> Dict[str, Any]:
        """Recompute weights. ``state["moved"]`` lists sleeves that changed book."""
        prev = self.state()
        live = set(prev["live"]) if "live" in prev else {n for n in self.cfg.sleeve_weights if n not in self.cfg.shadow_sleeves}
        sleeves: Dict[str, Any] = {}
        raw: Dict[str, float] = {}
        moved: List[str] = []
        for name, base in self.cfg.sleeve_weights.items():
            is_live = name in live
            rets = self._recent_returns(name, MAIN if is_live else SHADOW)
            t = ind.t_stat(rets)
            mult = 1.0
            note = f"base weight ({len(rets)}/{self.cfg.alloc_min_trades} trades before it is judged)"
            if not is_live:
                if len(rets) >= self.cfg.promote_min_trades and t >= self.cfg.promote_t_stat:
                    live.add(name)
                    moved.append(name)
                    is_live, rets, t = True, [], 0.0
                    note = "just promoted from trial - starts at base weight"
                    self.broker.log_decision(now, "allocator", "promote", f"{name} earned real capital: its paper-only trial record turned clearly positive")
                else:
                    note = f"on trial: {len(rets)} of {self.cfg.promote_min_trades} trades needed, score {t:.2f} (needs {self.cfg.promote_t_stat})"
            elif len(rets) >= self.cfg.alloc_min_trades:
                if t <= self.cfg.demote_t_stat:
                    live.discard(name)
                    moved.append(name)
                    is_live = False
                    note = f"moved to trial: its last {len(rets)} trades lost on balance (score {t:.2f})"
                    self.broker.log_decision(now, "allocator", "demote", f"{name} lost its real capital ({note}); it keeps trading on a paper-only trial until it recovers")
                else:
                    mult = max(0.5, min(1.5, 1.0 + 0.25 * t))
                    note = f"sized x{mult:.2f} on its last {len(rets)} trades (score {t:.2f})"
            raw[name] = base * mult if is_live else 0.0
            sleeves[name] = {
                "book": MAIN if is_live else SHADOW, "base": base, "multiplier": mult if is_live else 0.0, "trades": len(rets),
                "t_stat": round(t, 3), "mean_return": round(sum(rets) / len(rets), 5) if rets else 0.0, "note": note,
            }
        total = sum(raw.values())
        scale = 1.0 / total if total > 1.0 else 1.0
        for name in sleeves:
            sleeves[name]["weight"] = round(raw[name] * scale, 4)
        state = {"updated_ts": now, "live": sorted(live), "sleeves": sleeves, "moved": moved}
        if json.dumps(sleeves, sort_keys=True) != json.dumps(prev.get("sleeves"), sort_keys=True):
            self.broker.log_decision(
                now, "allocator", "weights",
                "Capital split: " + ", ".join(f"{n} {v['weight']:.0%}" + (" (on trial)" if v["book"] == SHADOW else "") for n, v in sleeves.items()),
                data=sleeves,
            )
        self.broker.set_state(self.STATE_KEY, state, now)
        return state

    def weight(self, sleeve: str) -> float:
        return float((self.state().get("sleeves", {}).get(sleeve) or {}).get("weight", self.cfg.sleeve_weights.get(sleeve, 0.0)))

    def book(self, sleeve: str) -> str:
        info = self.state().get("sleeves", {}).get(sleeve)
        if info:
            return info["book"]
        return SHADOW if sleeve in self.cfg.shadow_sleeves else MAIN


class StockAgent:
    def __init__(self, cfg: StockConfig, data: MarketData, broker: PaperBroker, *, news_feed=None, congress_feed=None, mode: str = "paper"):
        self.cfg, self.data, self.broker = cfg, data, broker
        self.news_feed = news_feed
        self.congress_feed = congress_feed
        self.mode = mode
        self.allocator = Allocator(cfg, broker)
        self.quotes: Dict[str, Quote] = {}
        self._daily: Dict[str, List[Bar]] = {}
        self._daily_day: Optional[str] = None
        self._day: Optional[str] = None
        self.now = 0.0
        self.minute = 0
        self.entries_halted = False
        self.tick_count = 0

    # ------------------------------------------------------------- utilities
    @property
    def day(self) -> str:
        return self._day or ""

    def price(self, symbol: str) -> Optional[float]:
        q = self.quotes.get(symbol)
        return q.price if q else None

    def daily(self, symbol: str) -> List[Bar]:
        return self._daily.get(symbol, [])

    def closes(self, symbol: str, *, with_live: bool = False) -> List[float]:
        closes = [b.close for b in self.daily(symbol)]
        if with_live:
            px = self.price(symbol)
            bars = self.daily(symbol)
            if px and bars and to_ny(bars[-1].ts).date().isoformat() < self.day:
                closes.append(px)
        return closes

    def ml_score(self, symbol: str) -> Optional[float]:
        """ML model's chance that ``symbol`` beats the benchmark over the next two weeks (advisory)."""
        if symbol == BENCHMARK:
            return None
        model = stock_model.get_model()
        if model is None:
            return None
        bench = {b.ts: b.close for b in self.daily(BENCHMARK)}
        pairs = [(b.close, bench[b.ts]) for b in self.daily(symbol) if b.ts in bench]
        score = model.predict([p[0] for p in pairs], [p[1] for p in pairs])
        return None if score is None else round(score, 4)

    def news_score(self, symbol: str) -> float:
        return symbol_sentiment(self.broker, symbol, self.now)

    def equity(self) -> float:
        return self.broker.equity()

    def budget(self, sleeve: str) -> float:
        """Dollars the sleeve may hold in total right now."""
        if self.allocator.book(sleeve) == SHADOW:
            return self.broker.shadow_notional * 5
        return self.equity() * self.allocator.weight(sleeve)

    def log(self, sleeve: str, action: str, detail: str, symbol: Optional[str] = None, data: Optional[dict] = None) -> None:
        self.broker.log_decision(self.now, sleeve, action, detail, symbol, data)

    # ---------------------------------------------------------------- orders
    def buy(self, sleeve: str, symbol: str, notional: float, reason: str, *, stop_price: Optional[float] = None, meta: Optional[dict] = None) -> Optional[Position]:
        """Risk-checked market buy. Returns the position, or None if refused."""
        book = self.allocator.book(sleeve)
        quote = self.quotes.get(symbol)
        if quote is None or self.now - quote.ts > self.cfg.max_quote_age_seconds:
            self.log(sleeve, "skip", f"no fresh quote for {symbol}; not buying blind", symbol)
            return None
        if self.entries_halted:
            self.log(sleeve, "skip", f"entries halted today; skipped buying {symbol}", symbol)
            return None
        if book == MAIN:
            equity = self.equity()
            if sleeve != "core":
                existing = self.broker.position(symbol, MAIN)
                notional = min(notional, equity * self.cfg.max_position_pct - (existing.value() if existing else 0.0))
            buffer = equity * self.cfg.cash_buffer_pct
            if sleeve != "core" and notional >= self.cfg.min_order_notional and self.broker.cash - buffer < notional:
                self._raise_cash_from_core(notional - (self.broker.cash - buffer))
            notional = min(notional, self.broker.cash - buffer)
        else:
            notional = min(notional, self.broker.shadow_notional)
        if notional < self.cfg.min_order_notional:
            return None
        try:
            pos = self.broker.buy(symbol, notional, quote.price, self.now, sleeve=sleeve, book=book, reason=reason, stop_price=stop_price, meta=meta)
        except OrderRejected as exc:
            self.log(sleeve, "rejected", str(exc), symbol)
            return None
        tag = " [trial]" if book == SHADOW else ""
        self.log(sleeve, "buy", f"Bought {pos.qty:g} {symbol} @ ${quote.price:,.2f}{tag} - {reason}", symbol,
                 {"notional": round(notional, 2), "price": quote.price, "stop": stop_price, "book": book,
                  "reason": reason, "ml_score": self.ml_score(symbol), "news": round(self.news_score(symbol), 3)})
        return pos

    def _raise_cash_from_core(self, needed: float) -> None:
        """The core holding is the account's cash-equivalent: sell some to fund a sleeve."""
        core_pos = self.broker.position(self.cfg.core_symbol, MAIN)
        px = self.price(self.cfg.core_symbol)
        if core_pos is None or core_pos.sleeve != "core" or not px or needed <= 0:
            return
        qty = min(core_pos.qty, round(needed * 1.003 / px, 4))
        try:
            self.broker.sell(core_pos.symbol, px, self.now, book=MAIN, qty=qty, reason="fund sleeve entry")
            self.log("core", "sell", f"Sold {qty:g} {core_pos.symbol} @ ${px:,.2f} to fund a new position", core_pos.symbol)
        except OrderRejected:
            pass

    def sell(self, position: Position, reason: str, *, price: Optional[float] = None) -> Optional[float]:
        px = price if price is not None else self.price(position.symbol)
        if px is None:
            self.log(position.sleeve, "skip", f"no quote to sell {position.symbol}", position.symbol)
            return None
        try:
            pnl = self.broker.sell(position.symbol, px, self.now, book=position.book, reason=reason)
        except OrderRejected as exc:
            self.log(position.sleeve, "rejected", str(exc), position.symbol)
            return None
        tag = " [trial]" if position.book == SHADOW else ""
        pct = pnl / position.cost if position.cost else 0.0
        self.log(position.sleeve, "sell", f"Sold {position.qty:g} {position.symbol} @ ${px:,.2f}{tag} for {pnl:+,.2f} ({pct:+.1%}) - {reason}",
                 position.symbol, {"pnl": round(pnl, 2), "pnl_pct": round(pct, 5), "price": px, "book": position.book})
        return pnl

    # ------------------------------------------------------------------ tick
    def _extra_symbols(self) -> List[str]:
        """Symbols outside the universe that still need a price: anything held,
        plus stocks a followed politician just disclosed buying."""
        extra = {p.symbol for book in (MAIN, SHADOW) for p in self.broker.positions(book)}
        if self.cfg.cg_enabled:
            followed = cg.followed_from_status(self.broker)
            since = self.now - self.cfg.cg_max_age_days * 86400
            for row in cg.fresh_followed_buys(self.broker.conn, followed, since_ts=since, min_value=self.cfg.cg_min_value)[:20]:
                extra.add(row["symbol"])
        known = set(self.cfg.universe)
        return sorted(s for s in extra if s not in known)

    async def _refresh_quotes(self) -> None:
        quotes = await self.data.get_quotes(list(self.cfg.universe) + self._extra_symbols())
        for sym, q in quotes.items():
            if q.price > 0:
                prior = self.quotes.get(sym)
                if q.name is None and prior is not None and prior.name:
                    q = Quote(q.symbol, q.price, q.ts, q.prev_close, q.day_volume, prior.name)
                self.quotes[sym] = q
                self.broker.mark(sym, q.price)

    async def _refresh_daily(self) -> None:
        if self._daily_day == self.day:
            return
        results = await asyncio.gather(*(self.data.get_bars(s, "1d", 320) for s in self.cfg.universe), return_exceptions=True)
        for sym, bars in zip(self.cfg.universe, results):
            if isinstance(bars, list) and bars:
                self._daily[sym] = bars
        self._daily_day = self.day

    def _start_of_day(self) -> None:
        self.entries_halted = False
        self.broker.set_state("day", {"day": self.day, "start_equity": self.equity()}, self.now)
        state = self.allocator.update(self.now)
        # A sleeve that changed book starts clean: close what it held in the old one.
        for name in state.get("moved", []):
            old_book = SHADOW if self.allocator.book(name) == MAIN else MAIN
            for pos in self.broker.positions(old_book, name):
                self.sell(pos, "sleeve moved between real and shadow capital")

    def _check_daily_loss(self) -> None:
        start = (self.broker.get_state("day") or {}).get("start_equity")
        if not start or self.entries_halted:
            return
        drawdown = self.equity() / start - 1.0
        if drawdown <= -self.cfg.daily_loss_halt_pct:
            self.entries_halted = True
            self.log("risk", "halt", f"Down {drawdown:.1%} today - no new entries until tomorrow; closing intraday trades")
            for pos in self.broker.positions(MAIN, "scalper"):
                self.sell(pos, "daily loss halt")

    def _check_stops(self) -> None:
        for book in (MAIN, SHADOW):
            for pos in self.broker.positions(book):
                if pos.stop_price is None:
                    continue
                px = self.price(pos.symbol)
                extremes = self.data.session_extremes(pos.symbol)
                if extremes is not None:  # replay on daily bars: honour the day's low
                    day_open, day_low = extremes
                    if day_low <= pos.stop_price:
                        self.sell(pos, f"stop ${pos.stop_price:,.2f} hit", price=min(pos.stop_price, day_open))
                    continue
                if px is not None and px <= pos.stop_price:
                    self.sell(pos, f"stop ${pos.stop_price:,.2f} hit")

    def _publish_watchlist(self) -> None:
        """Record, per symbol, what the agent saw and concluded on this review."""
        cfg = self.cfg
        ranked = []
        for sym in cfg.universe:
            closes = self.closes(sym)
            mom = ind.momentum(closes, cfg.mom_lookback, cfg.mom_skip)
            trend = ind.sma(closes, cfg.mom_trend_sma)
            if mom is not None and trend is not None and mom > 0 and closes[-1] >= trend and sym != cfg.core_symbol:
                ranked.append((mom, sym))
        ranked.sort(reverse=True)
        rank = {sym: i + 1 for i, (_, sym) in enumerate(ranked)}
        held = {p.symbol: p for p in self.broker.positions(MAIN)}
        shadow = {p.symbol: p for p in self.broker.positions(SHADOW)}
        for sym in cfg.universe:
            q = self.quotes.get(sym)
            if not q:
                continue
            closes = self.closes(sym, with_live=True)
            rsi2 = ind.rsi(closes, 2)
            long_avg = ind.sma(closes, cfg.regime_sma)
            above = bool(closes and long_avg is not None and closes[-1] >= long_avg)
            news = round(self.news_score(sym), 3)
            if sym in held:
                verdict = f"Holding ({held[sym].sleeve})"
            elif sym in shadow:
                verdict = f"Held on trial only ({shadow[sym].sleeve})"
            elif news < cfg.news_veto_below:
                verdict = "Avoiding: negative headlines"
            elif above and rsi2 is not None and rsi2 < cfg.pb_rsi_entry:
                verdict = "Oversold dip in an uptrend: buy candidate at the close"
            elif sym in rank and rank[sym] <= cfg.mom_top_k:
                verdict = f"Momentum leader #{rank[sym]}: buy candidate at the weekly rebalance"
            elif long_avg is not None and not above:
                verdict = "Below its long-term trend: staying out"
            elif long_avg is None:
                verdict = "Not enough history yet"
            else:
                verdict = "No setup: watching"
            signals = {
                "momentum": ind.momentum(self.closes(sym), cfg.mom_lookback, cfg.mom_skip), "momentum_rank": rank.get(sym),
                "rsi2": rsi2, "above_trend": above, "news": news, "verdict": verdict, "reviewed_ts": self.now,
                "ml_score": self.ml_score(sym),
            }
            bars = self.daily(sym)
            prev_close = q.prev_close
            if bars:
                last = bars[-1]
                prev_close = last.close if to_ny(last.ts).date().isoformat() < self.day else (bars[-2].close if len(bars) > 1 else prev_close)
            self.broker.upsert_quote(sym, q.price, q.ts, prev_close, q.name, signals)
        self.broker.set_state("last_review", {"ts": self.now, "symbols": len(cfg.universe)}, self.now)
        self.broker.set_state("ml_model", stock_model.describe(stock_model.get_model()), self.now)

    async def tick(self) -> Dict[str, Any]:
        """Run one decision cycle. Safe to call at any time; idles when closed."""
        self.now = self.data.now()
        ny = to_ny(self.now)
        self.minute = ny.hour * 60 + ny.minute
        self.tick_count += 1
        open_now = is_market_open(self.now)
        status = "market_closed"
        if open_now:
            day = ny.date().isoformat()
            new_day = day != self._day
            self._day = day
            await self._refresh_quotes()
            await self._refresh_daily()
            if new_day:
                saved = self.broker.get_state("day") or {}
                if saved.get("day") != day:
                    self._start_of_day()
            self._check_stops()
            self._check_daily_loss()
            for sleeve in SLEEVES:
                try:
                    await sleeve(self)
                except Exception as exc:  # one sleeve failing must not stop the others
                    self.log(sleeve.__name__, "error", f"{type(exc).__name__}: {exc}")
            if self.mode == "paper":
                self._publish_watchlist()
            self.broker.record_equity(self.now, benchmark=BENCHMARK, benchmark_price=self.price(BENCHMARK))
            status = "halted" if self.entries_halted else "trading"
        if self.news_feed is not None and (open_now or self.tick_count % 10 == 1):
            held = [p.symbol for p in self.broker.positions(MAIN)]
            await self.news_feed.refresh(self.cfg.universe, priority=held)
        if self.congress_feed is not None:
            try:  # disclosures are published around the clock; the feed rate-limits itself
                await self.congress_feed.refresh(self.now, self.data)
            except Exception as exc:
                self.log("congress", "error", f"{type(exc).__name__}: {exc}")
        heartbeat = {
            "ts": self.now, "status": status, "mode": self.mode, "tick": self.tick_count,
            "equity": self.equity(), "universe": len(self.cfg.universe),
            "data_errors": getattr(self.data, "error_count", 0), "last_data_error": getattr(self.data, "last_error", None),
        }
        self.broker.set_state("heartbeat", heartbeat, self.now)
        self.broker.commit()
        return heartbeat


# ============================================================== sleeves
def _market_regime(agent: StockAgent) -> tuple[bool, float]:
    """Risk-on while the benchmark is above its long average (with hysteresis)."""
    closes = agent.closes(BENCHMARK)
    avg = ind.sma(closes, agent.cfg.regime_sma)
    saved = agent.broker.get_state("regime")
    prev = (saved or {}).get("risk_on", True)
    if avg is None:
        risk_on = True
    elif prev:
        risk_on = closes[-1] >= avg * (1.0 - agent.cfg.regime_band)
    else:
        risk_on = closes[-1] > avg * (1.0 + agent.cfg.regime_band)
    if saved is None or risk_on != prev:
        agent.broker.set_state("regime", {"risk_on": risk_on, "since": agent.day}, agent.now)
        if saved is not None:
            agent.log("risk", "regime", f"Market regime is now {'risk-on' if risk_on else 'risk-off'}: {BENCHMARK} vs its {agent.cfg.regime_sma}-day average")
    return risk_on, (1.0 if risk_on else agent.cfg.regime_off_scale)


async def core(agent: StockAgent) -> None:
    """Park capital the sleeves are not using in the benchmark while risk-on."""
    cfg, name = agent.cfg, "core"
    if not cfg.core_enabled or agent.minute < 9 * 60 + 35:
        return
    risk_on, _ = _market_regime(agent)
    pos = agent.broker.position(cfg.core_symbol, MAIN)
    if pos is not None and pos.sleeve != name:
        return
    px = agent.price(cfg.core_symbol)
    if px is None:
        return
    equity = agent.equity()
    current = pos.value() if pos else 0.0
    others = agent.broker.positions_value(MAIN) - current
    target = max(0.0, equity * cfg.target_exposure - others) * (1.0 if risk_on else cfg.core_risk_off_scale)
    gap = target - current
    if target <= 0:
        if pos is not None:
            agent.sell(pos, "market below its long-term trend - stepping aside to cash")
    elif gap > equity * cfg.core_rebalance_band:
        agent.buy(name, cfg.core_symbol, gap, "idle capital rides the market while the trend is up")
    elif gap < -equity * cfg.core_rebalance_band and pos is not None:
        qty = round(-gap / px, 4)
        try:
            agent.broker.sell(cfg.core_symbol, px, agent.now, book=MAIN, qty=qty, reason="trim core to target exposure")
            agent.log(name, "sell", f"Trimmed {qty:g} {cfg.core_symbol} @ ${px:,.2f} to stay within target exposure", cfg.core_symbol)
        except OrderRejected:
            pass


async def momentum(agent: StockAgent) -> None:
    cfg, name = agent.cfg, "momentum"
    held = {p.symbol: p for p in agent.broker.positions(agent.allocator.book(name), name)}

    # Trail a volatility stop under every holding, every tick.
    for pos in held.values():
        bars = agent.daily(pos.symbol)
        a = ind.atr([b.high for b in bars], [b.low for b in bars], [b.close for b in bars], 14)
        if a and pos.high_water:
            trail = round(pos.high_water - cfg.mom_atr_stop_mult * a, 2)
            if pos.stop_price is None or trail > pos.stop_price:
                agent.broker.set_stop(pos.id, trail)

    ny = to_ny(agent.now)
    week = "%d-W%02d" % ny.isocalendar()[:2]
    state = agent.broker.get_state("momentum") or {}
    if state.get("week") == week or not (9 * 60 + 35 <= agent.minute <= 15 * 60 + 30):
        return

    risk_on, scale = _market_regime(agent)
    ranked = []
    for sym in cfg.universe:
        if cfg.core_enabled and sym == cfg.core_symbol:
            continue
        closes = agent.closes(sym)
        mom = ind.momentum(closes, cfg.mom_lookback, cfg.mom_skip)
        trend = ind.sma(closes, cfg.mom_trend_sma)
        if mom is None or trend is None or mom <= 0 or closes[-1] < trend:
            continue
        ranked.append((mom, sym))
    ranked.sort(reverse=True)
    order = [s for _, s in ranked]
    keep = set(order[: cfg.mom_keep_rank])
    targets = [s for s in order if s in held and s in keep][: cfg.mom_top_k]
    for sym in order:
        if len(targets) >= cfg.mom_top_k:
            break
        if sym in targets or sym in held:
            continue
        other = agent.broker.position(sym, MAIN)
        if other is not None:
            continue  # another sleeve owns it
        if agent.news_score(sym) < cfg.news_veto_below:
            agent.log(name, "skip", f"{sym} ranks high on momentum but recent headlines are negative; passing", sym)
            continue
        targets.append(sym)

    agent.log(name, "rebalance",
              f"Weekly rebalance ({'risk-on' if risk_on else 'risk-off, half size'}): leaders are " + (", ".join(targets) or "none"),
              data={"ranked": [{"symbol": s, "momentum": round(m, 4)} for m, s in ranked[:12]], "targets": targets, "scale": scale})

    for sym, pos in held.items():
        if sym not in targets:
            agent.sell(pos, "dropped out of the momentum leaders")

    per_name = agent.budget(name) * scale / cfg.mom_top_k
    for sym in targets:
        pos = agent.broker.position(sym, agent.allocator.book(name))
        current = pos.value() if pos else 0.0
        px = agent.price(sym)
        if px is None:
            continue
        if pos and current > per_name * 1.25:
            trim = (current - per_name) / px
            try:
                agent.broker.sell(sym, px, agent.now, book=pos.book, qty=trim, reason="trim to target weight")
                agent.log(name, "sell", f"Trimmed {trim:g} {sym} @ ${px:,.2f} back to target weight", sym)
            except OrderRejected:
                pass
        elif current < per_name * 0.75:
            bars = agent.daily(sym)
            a = ind.atr([b.high for b in bars], [b.low for b in bars], [b.close for b in bars], 14)
            stop = round(px - cfg.mom_atr_stop_mult * a, 2) if a else None
            mom = next((m for m, s in ranked if s == sym), 0.0)
            agent.buy(name, sym, per_name - current, f"momentum leader (+{mom:.0%} over 6 months, above its trend)", stop_price=stop)
    agent.broker.set_state("momentum", {"week": week, "targets": targets, "risk_on": risk_on}, agent.now)


async def pullback(agent: StockAgent) -> None:
    cfg, name = agent.cfg, "pullback"
    if agent.minute < 15 * 60 + 50:  # act on (nearly) the closing price
        return
    state = agent.broker.get_state("pullback") or {}
    if state.get("day") == agent.day:
        return
    book = agent.allocator.book(name)
    held = agent.broker.positions(book, name)
    for pos in held:
        closes = agent.closes(pos.symbol, with_live=True)
        px = agent.price(pos.symbol)
        if px is None or len(closes) < 6:
            continue
        r = ind.rsi(closes, 2)
        avg5 = ind.sma(closes, 5)
        days = sum(1 for b in agent.daily(pos.symbol) if b.ts > pos.opened_ts) + 1
        if avg5 is not None and px > avg5:
            agent.sell(pos, "bounced back above its 5-day average")
        elif r is not None and r > cfg.pb_rsi_exit:
            agent.sell(pos, f"no longer oversold (RSI-2 {r:.0f})")
        elif days >= cfg.pb_max_hold_days:
            agent.sell(pos, f"time stop after {days} days")

    held = agent.broker.positions(book, name)
    slots = cfg.pb_max_positions - len(held)
    if slots > 0:
        candidates = []
        for sym in cfg.universe:
            if agent.broker.position(sym, MAIN) or agent.broker.position(sym, book):
                continue
            closes = agent.closes(sym, with_live=True)
            trend = ind.sma(closes, cfg.pb_trend_sma)
            r = ind.rsi(closes, 2)
            if trend is None or r is None or closes[-1] < trend or r >= cfg.pb_rsi_entry:
                continue
            candidates.append((r, sym))
        candidates.sort()
        size = agent.budget(name) / cfg.pb_max_positions
        for r, sym in candidates:
            if slots <= 0:
                break
            if agent.news_score(sym) < cfg.news_veto_below:
                agent.log(name, "skip", f"{sym} is oversold but the headlines are bad - could be a real break, passing", sym)
                continue
            px = agent.price(sym)
            if px is None:
                continue
            if agent.buy(name, sym, size, f"oversold dip in an uptrend (RSI-2 {r:.0f})", stop_price=round(px * (1 - cfg.pb_stop_pct), 2)):
                slots -= 1
    agent.broker.set_state("pullback", {"day": agent.day}, agent.now)


async def scalper(agent: StockAgent) -> None:
    cfg, name = agent.cfg, "scalper"
    book = agent.allocator.book(name)
    held = agent.broker.positions(book, name)
    if agent.minute >= 15 * 60 + 50:
        for pos in held:
            agent.sell(pos, "flat into the close")
        return
    if agent.minute % 5 != 0 or not (10 * 60 <= agent.minute <= 14 * 60) or len(held) >= cfg.sc_max_positions:
        return
    state = agent.broker.get_state("scalper") or {}
    traded = set(state.get("traded", [])) if state.get("day") == agent.day else set()
    open_ts, _ = session_bounds(agent.now)
    n = cfg.sc_range_bars
    slots = cfg.sc_max_positions - len(held)
    for sym in cfg.universe:
        if slots <= 0:
            break
        if sym in traded or agent.broker.position(sym, MAIN) or agent.broker.position(sym, book):
            continue
        bars = await agent.data.get_bars(sym, "5m", 78 * 16)
        today = [b for b in bars if b.ts >= open_ts]
        if len(today) <= n:
            continue
        by_day: Dict[str, List[Bar]] = {}
        for b in bars:
            if b.ts < open_ts:
                by_day.setdefault(to_ny(b.ts).date().isoformat(), []).append(b)
        prior = [sum(x.volume for x in day_bars[:n]) for day_bars in list(by_day.values())[-14:] if len(day_bars) >= n]
        if len(prior) < 5:
            continue
        opening = today[:n]
        range_high, range_low = max(b.high for b in opening), min(b.low for b in opening)
        avg_vol = sum(prior) / len(prior)
        relvol = sum(b.volume for b in opening) / avg_vol if avg_vol > 0 else 0.0
        px = agent.price(sym)
        last = today[-1]
        if px is None or relvol < cfg.sc_min_relvol or range_high <= range_low:
            continue
        # Fresh breakout only: the latest closed bar is the first to close above the range.
        if last.close > range_high and all(b.close <= range_high for b in today[n:-1]):
            if agent.buy(name, sym, agent.budget(name) / cfg.sc_max_positions,
                         f"opening-range breakout on {relvol:.1f}x normal volume", stop_price=round(px - (range_high - range_low), 2)):
                traded.add(sym)
                slots -= 1
    agent.broker.set_state("scalper", {"day": agent.day, "traded": sorted(traded)}, agent.now)


async def congress(agent: StockAgent) -> None:
    """Copy fresh purchases disclosed by followed members of Congress."""
    cfg, name = agent.cfg, "congress"
    if not cfg.cg_enabled or not (9 * 60 + 45 <= agent.minute <= 15 * 60 + 45):
        return
    slot = f"{agent.day}-{agent.minute // 15}"
    state = agent.broker.get_state("congress_sleeve") or {}
    if state.get("slot") == slot:
        return
    conn = agent.broker.conn
    followed = cg.followed_from_status(agent.broker)
    book = agent.allocator.book(name)

    for pos in agent.broker.positions(book, name):
        pid = pos.meta.get("politician_id")
        sale = cg.followed_sale_since(conn, pid, pos.symbol, pos.opened_ts) if pid else None
        days = (agent.now - pos.opened_ts) / 86400.0
        if sale is not None:
            agent.sell(pos, f"{sale['politician']} disclosed selling it (filed {sale['filed_date']})")
        elif days >= cfg.cg_hold_days:
            agent.sell(pos, f"time limit after {days:.0f} days")

    handled = list(state.get("handled", []))
    seen = set(handled)
    slots = cfg.cg_max_positions - len(agent.broker.positions(book, name))
    since = agent.now - cfg.cg_max_age_days * 86400
    for row in cg.fresh_followed_buys(conn, followed, since_ts=since, min_value=cfg.cg_min_value):
        if slots <= 0:
            break
        if row["tx_id"] in seen:
            continue
        sym = row["symbol"]
        who = f"{row['politician']} disclosed buying {cg.describe_value(row['value'])} (traded {row['tx_date']}, filed {row['filed_date']})"
        if agent.broker.position(sym, MAIN) or agent.broker.position(sym, book):
            handled.append(row["tx_id"])
            continue
        if agent.news_score(sym) < cfg.news_veto_below:
            agent.log(name, "skip", f"{who} of {sym}, but recent headlines are negative; passing", sym)
            handled.append(row["tx_id"])
            continue
        px = agent.price(sym)
        if px is None:
            continue  # no quote yet: try again on the next pass
        size = agent.budget(name) / cfg.cg_max_positions
        meta = {"politician_id": row["politician_id"], "politician": row["politician"], "tx_id": row["tx_id"]}
        if agent.buy(name, sym, size, who, stop_price=round(px * (1 - cfg.cg_stop_pct), 2), meta=meta):
            slots -= 1
            handled.append(row["tx_id"])
        # A refused buy (stale quote, buys paused today) stays unhandled and is retried
        # until the disclosure ages out of the cg_max_age_days window.
    agent.broker.set_state("congress_sleeve", {"slot": slot, "handled": handled[-500:]}, agent.now)


SLEEVES = (momentum, pullback, scalper, congress, core)
