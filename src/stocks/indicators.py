"""Small, dependency-free technical indicators used by the stock sleeves."""

from __future__ import annotations

from typing import Optional, Sequence


def sma(values: Sequence[float], n: int) -> Optional[float]:
    if n <= 0 or len(values) < n:
        return None
    return sum(values[-n:]) / n


def rsi(values: Sequence[float], n: int = 14) -> Optional[float]:
    """Wilder RSI of the last value; None until there are n+1 points."""
    if len(values) < n + 1:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        delta = values[i] - values[i - 1]
        gains += max(delta, 0.0)
        losses += max(-delta, 0.0)
    avg_gain, avg_loss = gains / n, losses / n
    for i in range(n + 1, len(values)):
        delta = values[i] - values[i - 1]
        avg_gain = (avg_gain * (n - 1) + max(delta, 0.0)) / n
        avg_loss = (avg_loss * (n - 1) + max(-delta, 0.0)) / n
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def atr(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], n: int = 14) -> Optional[float]:
    """Simple-average true range over the last n bars."""
    if len(closes) < n + 1:
        return None
    total = 0.0
    for i in range(len(closes) - n, len(closes)):
        total += max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
    return total / n


def momentum(closes: Sequence[float], lookback: int, skip: int = 0) -> Optional[float]:
    """Return over ``lookback`` bars ending ``skip`` bars ago."""
    if len(closes) < lookback + 1 or skip >= lookback:
        return None
    end = closes[-1 - skip]
    start = closes[-1 - lookback]
    if start <= 0:
        return None
    return end / start - 1.0


def t_stat(returns: Sequence[float]) -> float:
    """t-statistic of the mean of ``returns`` (0 when undefined)."""
    n = len(returns)
    if n < 2:
        return 0.0
    mean = sum(returns) / n
    var = sum((r - mean) ** 2 for r in returns) / (n - 1)
    if var <= 0:
        return 0.0
    return mean / (var ** 0.5) * (n ** 0.5)
