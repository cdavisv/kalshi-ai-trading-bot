"""
Stop-Loss Calculator Module

Implements the 5-10% stop-loss logic recommended by Grok4 performance analysis.
Provides consistent stop-loss calculation across all trading strategies.

Key Features:
- 5-10% stop-loss based on entry price and confidence
- Adaptive stop-loss based on market volatility
- Take-profit targets to lock in gains
- Time-based exit strategies

Price-space convention
----------------------
All prices here are in the *held side's* price space: a NO position's entry
price is the NO contract price, and "current price" is the NO mid. In that
space profit always means the price went UP, regardless of side, because you
bought the side at its own price. Therefore stop-losses sit BELOW entry and
take-profits ABOVE entry for both YES and NO positions. (A previous version
inverted the levels for NO positions — which exited NO winners as "stop
losses" and booked NO losers as "take profit".)
"""

from typing import Dict, Optional
from datetime import datetime, timedelta
import math


class StopLossCalculator:
    """
    Centralized stop-loss calculation following Grok4 recommendations.
    
    Implements 5-10% stop-losses to prevent large losses as identified
    in the performance analysis.
    """
    
    # Grok4 recommended parameters
    MIN_STOP_LOSS_PCT = 0.05    # 5% minimum stop-loss
    MAX_STOP_LOSS_PCT = 0.10    # 10% maximum stop-loss  
    DEFAULT_STOP_LOSS_PCT = 0.07 # 7% default stop-loss
    
    # Take-profit targets
    MIN_TAKE_PROFIT_PCT = 0.15   # 15% minimum take-profit
    MAX_TAKE_PROFIT_PCT = 0.30   # 30% maximum take-profit
    DEFAULT_TAKE_PROFIT_PCT = 0.20 # 20% default take-profit

    MIN_TICK = 0.01  # Kalshi minimum price increment / price floor

    @classmethod
    def calculate_stop_loss_levels(
        cls,
        entry_price: float,
        side: str,
        confidence: Optional[float] = None,
        market_volatility: Optional[float] = None,
        time_to_expiry_days: Optional[float] = None,
        entry_bid: Optional[float] = None,
    ) -> Dict[str, float]:
        """
        Calculate stop-loss and take-profit levels following Grok4 recommendations.

        Args:
            entry_price: Position entry price (0.01 to 0.99)
            side: Position side ("YES" or "NO")
            confidence: AI confidence level (0.0 to 1.0)
            market_volatility: Estimated market volatility
            time_to_expiry_days: Days until market expires
            entry_bid: Held side's best bid at entry, when known. Stops are
                triggered on the bid, so the stop is kept at least one tick
                below it — otherwise a spread wider than the stop distance
                would stop the position out before the market moves.

        Returns:
            Dictionary with stop_loss_price, take_profit_price, max_hold_hours
        """
        
        # Validate inputs
        entry_price = max(0.01, min(0.99, entry_price))
        confidence = confidence or 0.7
        market_volatility = market_volatility or 0.2
        time_to_expiry_days = time_to_expiry_days or 30.0
        
        # Calculate stop-loss percentage based on confidence
        # Higher confidence = tighter stop-loss (more aggressive)
        # Lower confidence = wider stop-loss (more defensive)
        if confidence >= 0.8:
            stop_loss_pct = cls.MIN_STOP_LOSS_PCT  # 5% for high confidence
        elif confidence >= 0.6:
            stop_loss_pct = cls.DEFAULT_STOP_LOSS_PCT  # 7% for medium confidence  
        else:
            stop_loss_pct = cls.MAX_STOP_LOSS_PCT  # 10% for low confidence
            
        # Adjust for market volatility
        # Higher volatility = wider stops to avoid getting stopped out by noise
        volatility_adjustment = min(1.5, 1.0 + (market_volatility - 0.2))
        adjusted_stop_loss_pct = stop_loss_pct * volatility_adjustment
        
        # Calculate take-profit percentage (inverse of stop-loss logic)
        # Higher confidence = wider take-profit targets
        if confidence >= 0.8:
            take_profit_pct = cls.MAX_TAKE_PROFIT_PCT  # 30% for high confidence
        elif confidence >= 0.6:
            take_profit_pct = cls.DEFAULT_TAKE_PROFIT_PCT  # 20% for medium confidence
        else:
            take_profit_pct = cls.MIN_TAKE_PROFIT_PCT  # 15% for low confidence
            
        # Levels are side-symmetric: entry/current prices are quoted in the
        # held side's own price space, where profit is always price-up.
        stop_loss_price = entry_price * (1 - adjusted_stop_loss_pct)
        take_profit_price = entry_price * (1 + take_profit_pct)


        # Ensure prices are within valid bounds (1¢ to 99¢)
        stop_loss_price = max(0.01, min(0.99, stop_loss_price))
        take_profit_price = max(0.01, min(0.99, take_profit_price))
        
        # Calculate maximum hold time based on time to expiry
        # Hold for maximum 50% of time to expiry, or 72 hours, whichever is less
        max_hold_hours = min(72, time_to_expiry_days * 24 * 0.5)
        max_hold_hours = max(6, max_hold_hours)  # Minimum 6 hours

        final_stop = cls.clamp_stop_below_entry(entry_price, round(stop_loss_price, 2))
        if entry_bid is not None and 0 < float(entry_bid) < entry_price:
            final_stop = cls.clamp_stop_below_entry(float(entry_bid), final_stop)

        return {
            'stop_loss_price': final_stop,
            'take_profit_price': round(take_profit_price, 2),
            'max_hold_hours': int(max_hold_hours),
            'stop_loss_pct': round(adjusted_stop_loss_pct * 100, 1),
            'take_profit_pct': round(take_profit_pct * 100, 1),
            'target_confidence_change': 0.15  # Exit if confidence drops 15%
        }
    
    @classmethod
    def calculate_simple_stop_loss(
        cls,
        entry_price: float,
        side: str,
        stop_loss_pct: float = DEFAULT_STOP_LOSS_PCT
    ) -> float:
        """
        Simple stop-loss calculation for quick use.
        
        Args:
            entry_price: Position entry price
            side: Position side ("YES" or "NO")
            stop_loss_pct: Stop-loss percentage (default 7%)
            
        Returns:
            Stop-loss price
        """
        stop_loss_price = entry_price * (1 - stop_loss_pct)
        return cls.clamp_stop_below_entry(
            entry_price, max(0.01, min(0.99, round(stop_loss_price, 2)))
        )

    @classmethod
    def clamp_stop_below_entry(cls, entry_price: float, stop_loss_price: float) -> float:
        """
        Keep a long position's stop at least one tick (1c) below its entry.

        Cent rounding can otherwise land the stop ON the entry for cheap
        contracts (entry 0.10 -> 0.095 -> 0.10), which stops the position out
        with no adverse move. The stop never goes below the 1c price floor.
        """
        one_tick_below = math.floor((float(entry_price) - cls.MIN_TICK) * 100 + 1e-9) / 100
        return round(max(cls.MIN_TICK, min(float(stop_loss_price), one_tick_below)), 2)

    @classmethod
    def is_stop_loss_triggered(
        cls,
        position_side: str,
        entry_price: float,
        current_price: float,
        stop_loss_price: float
    ) -> bool:
        """
        Check if stop-loss should be triggered.
        
        Args:
            position_side: "YES" or "NO"
            entry_price: Original entry price
            current_price: Current market price
            stop_loss_price: Calculated stop-loss price
            
        Returns:
            True if stop-loss should be triggered
        """
        # Side-symmetric: current_price is in the held side's price space, so
        # a loss is always the price dropping below the stop level. The price
        # must also be strictly below entry: a stop sitting on the entry (1c
        # contracts, legacy rows) must not fire with no adverse move.
        return current_price <= stop_loss_price and current_price < entry_price
    
    @classmethod
    def calculate_pnl_at_stop_loss(
        cls,
        entry_price: float,
        stop_loss_price: float,
        quantity: float,
        side: str
    ) -> float:
        """
        Calculate P&L if stop-loss is triggered.
        
        Returns:
            Expected P&L (negative for loss)
        """
        return (stop_loss_price - entry_price) * quantity

    @classmethod
    def normalize_exit_levels(
        cls,
        entry_price: float,
        stop_loss_price: Optional[float],
        take_profit_price: Optional[float],
    ) -> tuple[Optional[float], Optional[float]]:
        """
        Repair exit levels persisted by the old inverted NO-side logic.

        Legacy NO positions stored their stop ABOVE entry and take-profit
        BELOW entry. In side-price space those are mirrored around the entry
        price, so reflect them back: same distance, correct direction.

        Returns:
            (stop_loss_price, take_profit_price), corrected when inverted.
        """
        fixed_stop = stop_loss_price
        fixed_tp = take_profit_price
        if stop_loss_price is not None and stop_loss_price > entry_price:
            fixed_stop = max(0.01, min(0.99, entry_price - (stop_loss_price - entry_price)))
        if take_profit_price is not None and take_profit_price < entry_price:
            fixed_tp = max(0.01, min(0.99, entry_price + (entry_price - take_profit_price)))
        return fixed_stop, fixed_tp


# Convenience function for backward compatibility
def calculate_stop_loss_levels(
    entry_price: float,
    side: str,
    confidence: Optional[float] = None,
    **kwargs
) -> Dict[str, float]:
    """Convenience function that uses the StopLossCalculator class."""
    return StopLossCalculator.calculate_stop_loss_levels(
        entry_price=entry_price,
        side=side,
        confidence=confidence,
        **kwargs
    ) 
