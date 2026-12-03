"""Replay the stock agent over historical bars.

The backtest drives the *same* ``StockAgent.tick()`` used live against a
``ReplayMarketData`` clock, so there is no separate "backtest strategy" that
can drift from what actually trades.

Two modes:

``daily``     Years of daily bars. Two ticks per session (09:35 trades at the
              open, 15:55 trades at ~the close). Tests the swing sleeves.
``intraday``  ~60 days of 5-minute bars, one tick per bar. Tests all sleeves
              including the intraday scalper.

Caveats that make results optimistic, stated plainly: the default universe was
chosen today (survivorship bias - it contains this cycle's winners), closing
trades assume a fill at the official close, and there is no historical news.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from src.stocks.agent import BENCHMARK, StockAgent, StockConfig
from src.stocks.broker import MAIN, SHADOW, PaperBroker
from src.stocks.data import Bar, ReplayMarketData, download_history, is_trading_day, to_ny


@dataclass
class BacktestResult:
    mode: str
    start: str
    end: str
    days: int
    start_equity: float
    end_equity: float
    total_return: float
    cagr: float
    sharpe: float
    max_drawdown: float
    benchmark_return: float
    benchmark_cagr: float
    benchmark_sharpe: float
    benchmark_max_drawdown: float
    trades: int
    win_rate: float
    avg_trade_pct: float
    exposure: float
    sleeves: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    equity_curve: List[tuple] = field(default_factory=list)

    def summary(self) -> str:
        lines = [
            f"Backtest ({self.mode}) {self.start} -> {self.end}  [{self.days} sessions]",
            f"  Agent      return {self.total_return:+.1%}  CAGR {self.cagr:+.1%}  Sharpe {self.sharpe:.2f}  max drawdown {self.max_drawdown:.1%}  avg exposure {self.exposure:.0%}",
            f"  {BENCHMARK} hold   return {self.benchmark_return:+.1%}  CAGR {self.benchmark_cagr:+.1%}  Sharpe {self.benchmark_sharpe:.2f}  max drawdown {self.benchmark_max_drawdown:.1%}",
            f"  Closed trades {self.trades}  win rate {self.win_rate:.0%}  avg trade {self.avg_trade_pct:+.2%}",
        ]
        for name, s in self.sleeves.items():
            lines.append(
                f"    {name:9s} [{s['book']}] trades {s['trades']:4d}  win {s['win_rate']:.0%}  avg {s['avg_pct']:+.2%}  P&L ${s['pnl']:+,.0f}"
            )
        return "\n".join(lines)


def _daily_stats(equity_by_day: Sequence[float]) -> tuple[float, float]:
    """(annualised Sharpe, max drawdown) from end-of-day equity."""
    rets = [b / a - 1.0 for a, b in zip(equity_by_day, equity_by_day[1:]) if a > 0]
    sharpe = 0.0
    if len(rets) > 2 and statistics.pstdev(rets) > 0:
        sharpe = statistics.mean(rets) / statistics.stdev(rets) * math.sqrt(252)
    peak, max_dd = -math.inf, 0.0
    for value in equity_by_day:
        peak = max(peak, value)
        if peak > 0:
            max_dd = min(max_dd, value / peak - 1.0)
    return sharpe, max_dd


def _cagr(total_return: float, sessions: int) -> float:
    years = sessions / 252.0
    if years <= 0 or total_return <= -1:
        return 0.0
    return (1.0 + total_return) ** (1.0 / years) - 1.0


async def load_bars(universe: Sequence[str], mode: str) -> Dict[str, Dict[str, List[Bar]]]:
    daily = await download_history(universe, "1d", "10y")
    bars: Dict[str, Dict[str, List[Bar]]] = {s: {"1d": b} for s, b in daily.items()}
    if mode == "intraday":
        five = await download_history(universe, "5m", "60d")
        for sym, series in five.items():
            bars.setdefault(sym, {})["5m"] = series
    return bars


async def run_backtest(
    cfg: Optional[StockConfig] = None,
    *,
    mode: str = "daily",
    bars: Optional[Dict[str, Dict[str, List[Bar]]]] = None,
    start_ts: Optional[float] = None,
    end_ts: Optional[float] = None,
    db_path: str = ":memory:",
    warmup_sessions: int = 260,
) -> BacktestResult:
    cfg = cfg or StockConfig()
    bars = bars if bars is not None else await load_bars(cfg.universe, mode)
    cfg.universe = [s for s in cfg.universe if s in bars]
    data = ReplayMarketData(bars, daily_synthetic=(mode == "daily"))
    broker = PaperBroker(db_path, starting_cash=cfg.starting_cash)
    if db_path != ":memory:":
        broker.reset(cfg.starting_cash)
    agent = StockAgent(cfg, data, broker, mode="backtest")

    bench = bars[BENCHMARK]["1d"]
    if mode == "daily":
        sessions = [b for b in bench[warmup_sessions:]]
        ticks = []
        for b in sessions:
            ticks += [b.ts + 5 * 60, b.ts + 6 * 3600 + 25 * 60]  # 09:35 and 15:55
    else:
        ticks = [t for t in data.timeline("5m")]
        first = ticks[0] if ticks else 0
        sessions = [b for b in bench if b.ts >= first - 3600]
    if start_ts:
        ticks = [t for t in ticks if t >= start_ts]
    if end_ts:
        ticks = [t for t in ticks if t <= end_ts]
    if not ticks:
        raise ValueError("no bars in the requested window")

    eod: Dict[str, float] = {}
    exposure_sum, exposure_n = 0.0, 0
    for ts in ticks:
        data.set_now(ts)
        hb = await agent.tick()
        if hb["status"] == "market_closed":
            continue
        equity = hb["equity"]
        eod[to_ny(ts).date().isoformat()] = equity
        exposure_sum += broker.positions_value(MAIN) / equity if equity > 0 else 0.0
        exposure_n += 1

    days = sorted(eod)
    curve = [cfg.starting_cash] + [eod[d] for d in days]
    sharpe, max_dd = _daily_stats(curve)
    total = curve[-1] / cfg.starting_cash - 1.0

    bench_by_day = {to_ny(b.ts).date().isoformat(): b for b in bench}
    bench_curve = [bench_by_day[days[0]].open] + [bench_by_day[d].close for d in days if d in bench_by_day]
    b_sharpe, b_dd = _daily_stats(bench_curve)
    b_total = bench_curve[-1] / bench_curve[0] - 1.0

    sleeves: Dict[str, Dict[str, Any]] = {}
    all_main: List[float] = []
    for name in ["core", *cfg.sleeve_weights]:
        for book in (MAIN, SHADOW):
            rows = broker.closed_trades(book=book, sleeve=name, limit=1_000_000)
            if not rows:
                continue
            pcts = [r["pnl_pct"] for r in rows]
            if book == MAIN:
                all_main += pcts
            sleeves[name if book == MAIN else f"{name}*"] = {
                "book": book, "trades": len(rows), "win_rate": sum(1 for p in pcts if p > 0) / len(pcts),
                "avg_pct": sum(pcts) / len(pcts), "pnl": sum(r["pnl"] for r in rows),
            }
    result = BacktestResult(
        mode=mode, start=days[0], end=days[-1], days=len(days), start_equity=cfg.starting_cash, end_equity=curve[-1],
        total_return=total, cagr=_cagr(total, len(days)), sharpe=sharpe, max_drawdown=max_dd,
        benchmark_return=b_total, benchmark_cagr=_cagr(b_total, len(days)), benchmark_sharpe=b_sharpe,
        benchmark_max_drawdown=b_dd, trades=len(all_main),
        win_rate=(sum(1 for p in all_main if p > 0) / len(all_main)) if all_main else 0.0,
        avg_trade_pct=(sum(all_main) / len(all_main)) if all_main else 0.0,
        exposure=exposure_sum / exposure_n if exposure_n else 0.0, sleeves=sleeves,
        equity_curve=[(d, eod[d]) for d in days],
    )
    if db_path == ":memory:":
        broker.close()
    else:
        agent._publish_watchlist()
        broker.set_state("backtest", {k: v for k, v in result.__dict__.items() if k != "equity_curve"})
        broker.commit()
        broker.close()
    return result
