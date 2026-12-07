#!/usr/bin/env python3
"""
Kalshi AI Trading Bot — Unified Trading Runtime

This module owns the canonical orchestrator class that the CLI instantiates
for every paper / shadow / live run. It coordinates ingestion, the unified
trading system, position tracking, and performance evaluation as a single
asynchronous workload.

Both `cli.py run` (default disciplined ensemble) and `cli.py run` with the
aggressive-mode flag construct the same `UnifiedTradingBot`; the only
difference between the two paths is settings overrides applied BEFORE
construction.
"""

import asyncio
import argparse
import os
import signal
from datetime import datetime, timedelta
from typing import Optional

from src.jobs.trade import run_trading_job
from src.jobs.ingest import run_ingestion
from src.jobs.track import run_tracking
from src.jobs.evaluate import run_evaluation
from src.utils.logging_setup import setup_logging, get_trading_logger
from src.utils.database import DatabaseManager
from src.clients.kalshi_client import KalshiClient
from src.clients.model_router import ModelRouter
from src.config.settings import settings

from src.strategies.unified_trading_system import run_unified_trading_system, TradingSystemConfig
from beast_mode_dashboard import BeastModeDashboard


class UnifiedTradingBot:
    """
    Unified Trading Bot — Advanced Multi-Strategy Trading Runtime

    Orchestrates all advanced strategies:
    1. Market Making (spread profits)
    2. Directional Trading (AI predictions with portfolio optimization)
    3. Arbitrage Detection (future feature)

    Features:
    - Unlimited market deadlines with dynamic exits
    - Cost controls and budget management
    - Real-time performance monitoring
    - Risk management and rebalancing

    Note: this class was renamed from the legacy ``BeastModeBot`` orchestrator
    that previously lived at the repo root. Behavior, constructor signature,
    and attributes are unchanged — only the module path and class name moved.
    """

    def __init__(
        self,
        live_mode: bool = False,
        dashboard_mode: bool = False,
        shadow_mode: bool = False,
    ):
        self.live_mode = live_mode
        self.dashboard_mode = dashboard_mode
        self.shadow_mode = shadow_mode
        self.logger = get_trading_logger("unified_bot")
        self.shutdown_event = asyncio.Event()
        self.background_tasks: list[asyncio.Task] = []
        self.model_router: Optional[ModelRouter] = None

        # Set live trading in settings
        settings.trading.live_trading_enabled = live_mode
        settings.trading.paper_trading_mode = not live_mode
        settings.trading.shadow_mode_enabled = shadow_mode
        mode_label = (
            "LIVE TRADING"
            if live_mode
            else "SHADOW TRADING"
            if shadow_mode
            else "PAPER TRADING"
        )
        self.logger.info("Resolved runtime mode", mode=mode_label)
        self.logger.info(
            "Resolved trading settings",
            live_trading_enabled=settings.trading.live_trading_enabled,
            paper_trading_mode=settings.trading.paper_trading_mode,
            shadow_mode_enabled=getattr(settings.trading, "shadow_mode_enabled", False),
        )

        self.logger.info(
            f"Unified Trading Bot initialized - "
            f"Mode: {'LIVE TRADING' if live_mode else 'SHADOW TRADING' if shadow_mode else 'PAPER TRADING'}"
        )
        self.logger.info(f"CLI live_mode parameter: {live_mode}")
        self.logger.info(f"settings.trading.live_trading_enabled: {settings.trading.live_trading_enabled}")
        self.logger.info(f"settings.trading.paper_trading_mode: {settings.trading.paper_trading_mode}")

        if live_mode:
            self.logger.warning("LIVE TRADING MODE ENABLED - REAL MONEY WILL BE USED")
            self.logger.warning("All orders will be placed on the Kalshi exchange")
        elif shadow_mode:
            self.logger.info(
                "Shadow mode enabled - paper orders will execute while live counterparts are logged"
            )
        else:
            self.logger.info("Paper trading mode - orders will be simulated")

    def request_shutdown(self) -> None:
        """Request a clean shutdown for any in-flight runtime."""
        if not self.shutdown_event.is_set():
            self.logger.info("Shutdown requested")
            self.shutdown_event.set()
        for task in list(self.background_tasks):
            if not task.done():
                task.cancel()

    async def _cleanup_runtime(self, kalshi_client: Optional[KalshiClient] = None) -> None:
        """Cancel background tasks and close shared clients."""
        self.request_shutdown()
        if self.background_tasks:
            await asyncio.gather(*self.background_tasks, return_exceptions=True)
            self.background_tasks = []

        if self.model_router is not None:
            await self.model_router.close()
            self.model_router = None

        if kalshi_client is not None:
            await kalshi_client.close()

    async def run_single_cycle(self):
        """Run one ingestion plus one trading pass, then exit."""
        self.logger.info("Starting single-cycle safety run")
        db_manager = DatabaseManager()
        await self._ensure_database_ready(db_manager)

        market_queue = asyncio.Queue()
        self.logger.info("Running single ingestion pass before trading")
        await run_ingestion(db_manager, market_queue)

        results = await run_trading_job(shadow_mode=self.shadow_mode)
        self.logger.info("Single-cycle safety run complete")
        return results

    async def run_smoke_test(self):
        """Run a no-LLM smoke test to validate startup and shutdown paths."""
        self.logger.info("Starting no-LLM smoke test")
        db_manager = DatabaseManager()
        await self._ensure_database_ready(db_manager)

        market_queue = asyncio.Queue()
        self.logger.info("Running single ingestion pass for smoke test")
        await run_ingestion(db_manager, market_queue)

        self.logger.info("Smoke test complete without entering AI trading")
        return {"ingestion_completed": True}

    async def run_dashboard_mode(self):
        """Run in live dashboard mode with real-time updates."""
        try:
            self.logger.info("Starting Unified Trading Bot Dashboard Mode")
            dashboard = BeastModeDashboard()
            # Initialize the database so all tables exist before the dashboard queries them
            await dashboard.db_manager.initialize()
            await dashboard.show_live_dashboard()
        except KeyboardInterrupt:
            self.logger.info("Dashboard mode stopped")
        except Exception as e:
            self.logger.error(f"Error in dashboard mode: {e}")

    async def run_trading_mode(self):
        """Run the unified trading system with all strategies."""
        kalshi_client: Optional[KalshiClient] = None
        try:
            self.logger.info("UNIFIED TRADING BOT STARTED")
            self.logger.info(
                "Trading Mode: "
                f"{'LIVE' if self.live_mode else 'SHADOW' if self.shadow_mode else 'PAPER'}"
            )
            self.logger.info(f"Daily AI Budget: ${settings.trading.daily_ai_budget}")
            self.logger.info(f"Features: Market Making + Portfolio Optimization + Dynamic Exits")

            # Initialize database FIRST and wait for completion
            self.logger.info("Initializing database...")
            db_manager = DatabaseManager()
            await self._ensure_database_ready(db_manager)
            self.logger.info("Database initialization complete")

            # Initialize other components
            kalshi_client = KalshiClient()

            # Initialize multi-model router — all models via OpenRouter
            self.model_router = ModelRouter(db_manager=db_manager)
            self.logger.info(
                "ModelRouter initialized for multi-model ensemble",
                provider=settings.api.resolve_llm_provider(),
                ensemble_enabled=settings.ensemble.enabled,
            )

            # Small delay to ensure everything is ready
            await asyncio.sleep(1)

            # Start market ingestion first
            self.logger.info("Starting market ingestion...")
            # Run initial ingestion synchronously so trading cycles have data
            self.logger.info("Running initial market ingestion (this may take 1-2 minutes)...")
            market_queue = asyncio.Queue()
            await run_ingestion(db_manager, market_queue)
            self.logger.info("Initial market ingestion complete. Starting trading cycles.")

            # Then start background refresh loop
            ingestion_task = asyncio.create_task(self._run_market_ingestion(db_manager, kalshi_client))

            # Run remaining background tasks
            self.logger.info("Starting trading and monitoring tasks...")
            self.background_tasks = [
                ingestion_task,  # Already started
                asyncio.create_task(self._run_trading_cycles(db_manager, kalshi_client)),
                asyncio.create_task(self._run_position_tracking(db_manager, kalshi_client)),
                asyncio.create_task(self._run_performance_evaluation(db_manager))
            ]
            if bool(getattr(settings.weather, "enabled", True)) and bool(
                getattr(settings.weather, "scan_trade_enabled", False)
            ):
                self.background_tasks.append(
                    asyncio.create_task(
                        self._run_weather_scan(db_manager, kalshi_client)
                    )
                )
            if bool(getattr(settings.trading, "result_backfill_enabled", True)):
                self.background_tasks.append(
                    asyncio.create_task(
                        self._run_settlement_backfill(db_manager, kalshi_client)
                    )
                )

            from src.review.job import auto_review_enabled

            if auto_review_enabled():
                self.background_tasks.append(asyncio.create_task(self._run_agent_reviews()))

            # Setup shutdown handler
            def signal_handler():
                self.logger.info("Shutdown signal received")
                self.request_shutdown()

            # Handle Ctrl+C gracefully
            for sig in [signal.SIGINT, signal.SIGTERM]:
                signal.signal(sig, lambda s, f: signal_handler())

            # Wait for shutdown or completion
            await asyncio.gather(*self.background_tasks, return_exceptions=True)

            self.logger.info("Unified Trading Bot shut down gracefully")

        except asyncio.CancelledError:
            self.logger.info("Trading mode cancelled")
            raise
        except Exception as e:
            self.logger.error(f"Error in Unified Trading Bot: {e}")
            raise
        finally:
            await self._cleanup_runtime(kalshi_client)

    async def _ensure_database_ready(self, db_manager: DatabaseManager):
        """Ensure database is fully initialized before starting any tasks."""
        try:
            # Initialize the database first to create all tables
            await db_manager.initialize()

            # Verify tables exist by checking one of them
            import aiosqlite
            async with aiosqlite.connect(db_manager.db_path) as db:
                await db.execute("SELECT COUNT(*) FROM positions LIMIT 1")
                await db.execute("SELECT COUNT(*) FROM markets LIMIT 1")
                await db.execute("SELECT COUNT(*) FROM trade_logs LIMIT 1")

            self.logger.info("Database tables verified and ready")
        except Exception as e:
            self.logger.error(f"Database initialization failed: {e}")
            raise

    async def _run_market_ingestion(self, db_manager: DatabaseManager, kalshi_client: KalshiClient):
        """Background task for market data ingestion."""
        while not self.shutdown_event.is_set():
            try:
                # Create a queue for market ingestion (though we're not using it here)
                market_queue = asyncio.Queue()
                await run_ingestion(db_manager, market_queue)
                await asyncio.sleep(300)  # Run every 5 minutes (much slower to prevent 429s)
            except Exception as e:
                self.logger.error(f"Error in market ingestion: {e}")
                await asyncio.sleep(60)

    async def _run_trading_cycles(self, db_manager: DatabaseManager, kalshi_client: KalshiClient):
        """Main trading cycles."""
        cycle_count = 0

        while not self.shutdown_event.is_set():
            try:
                # Check daily AI cost limits before starting cycle
                if not await self._check_daily_ai_limits():
                    # Sleep until next day if limits reached
                    await self._sleep_until_next_day()
                    continue

                cycle_count += 1
                self.logger.info(f"Starting Trading Cycle #{cycle_count}")

                # Run the unified trading system
                results = await run_trading_job(shadow_mode=self.shadow_mode)

                if results and results.total_positions > 0:
                    self.logger.info(
                        f"Cycle #{cycle_count} Complete - "
                        f"Positions: {results.total_positions}, "
                        f"Capital Used: ${results.total_capital_used:.0f} ({results.capital_efficiency:.1%}), "
                        f"Expected Return: {results.expected_annual_return:.1%}"
                    )
                else:
                    self.logger.info(f"Cycle #{cycle_count} Complete - No new positions created")

                # Wait for next cycle (60 seconds)
                await asyncio.sleep(60)

            except Exception as e:
                self.logger.error(f"Error in trading cycle #{cycle_count}: {e}")
                await asyncio.sleep(60)

    async def _check_daily_ai_limits(self) -> bool:
        """
        Check if we should continue trading based on daily AI cost limits.
        Returns True if we can continue, False if we should pause.
        """
        if not settings.trading.enable_daily_cost_limiting:
            return True

        # Delegate to model_router which owns the daily tracker
        if hasattr(self, "model_router") and self.model_router is not None:
            can_proceed = await self.model_router.check_daily_limits()
            if not can_proceed:
                tracker = self.model_router.daily_tracker
                self.logger.warning(
                    "Daily AI cost limit reached - trading paused",
                    daily_cost=tracker.total_cost,
                    daily_limit=tracker.daily_limit,
                    requests_today=tracker.request_count,
                )
            return can_proceed

        return True

    async def _sleep_until_next_day(self):
        """Sleep until the next day (midnight) when daily limits reset."""
        if not settings.trading.sleep_when_limit_reached:
            # Just sleep for a normal cycle if sleep is disabled
            await asyncio.sleep(60)
            return

        # Calculate time until next day
        now = datetime.now()
        next_day = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        seconds_until_next_day = (next_day - now).total_seconds()

        # Ensure we don't sleep for more than 24 hours (safety check)
        max_sleep = 24 * 60 * 60  # 24 hours
        sleep_time = min(seconds_until_next_day, max_sleep)

        if sleep_time > 0:
            hours_to_sleep = sleep_time / 3600
            self.logger.info(
                f"Sleeping until next day to reset AI limits - {hours_to_sleep:.1f} hours"
            )

            # Sleep in chunks to allow for graceful shutdown
            chunk_size = 300  # 5 minutes per chunk
            while sleep_time > 0 and not self.shutdown_event.is_set():
                current_chunk = min(chunk_size, sleep_time)
                await asyncio.sleep(current_chunk)
                sleep_time -= current_chunk

            self.logger.info("Daily AI limits reset - resuming trading")
        else:
            # Safety fallback
            await asyncio.sleep(60)

    async def _run_position_tracking(self, db_manager: DatabaseManager, kalshi_client: KalshiClient):
        """Background task for position tracking and exit strategies."""
        while not self.shutdown_event.is_set():
            try:
                await run_tracking(db_manager, shadow_mode=self.shadow_mode)
                await asyncio.sleep(120)  # Check positions every 2 minutes (slower to reduce API load)
            except Exception as e:
                self.logger.error(f"Error in position tracking: {e}")
                await asyncio.sleep(30)

    async def _run_performance_evaluation(self, db_manager: DatabaseManager):
        """Background task for performance evaluation."""
        while not self.shutdown_event.is_set():
            try:
                await run_evaluation()
                await asyncio.sleep(300)  # Run every 5 minutes
            except Exception as e:
                self.logger.error(f"Error in performance evaluation: {e}")
                await asyncio.sleep(300)

    async def _refresh_weather_ml_model(self) -> None:
        """Retrain the weather station model when it is missing or stale."""
        if not bool(getattr(settings.weather, "ml_enabled", False)):
            return
        try:
            from src.ml.weather_model import ensure_fresh_model

            model = await ensure_fresh_model(
                max_age_days=float(getattr(settings.weather, "ml_retrain_days", 7.0) or 7.0)
            )
            if model is not None:
                self.logger.info(
                    "Weather ML model retrained",
                    kinds={k: v.validated for k, v in model.kinds.items()},
                )
        except Exception as e:  # training is best-effort; the scan runs without it
            self.logger.warning(f"Weather ML retrain skipped: {e}")

    async def _run_weather_scan(self, db_manager: DatabaseManager, kalshi_client: KalshiClient):
        """
        Background task: deterministic weather edge scanner.

        Forecasts move on model-run cadence (hours), not seconds, so a
        30-minute sweep is plenty. No LLM calls — this loop costs nothing
        but a handful of HTTP requests per cycle.
        """
        from src.jobs.weather_scan import run_weather_scan

        while not self.shutdown_event.is_set():
            try:
                await self._refresh_weather_ml_model()
                summary = await run_weather_scan(
                    db_manager=db_manager,
                    kalshi_client=kalshi_client,
                    execute=True,
                )
                self.logger.info(
                    "Weather scan cycle complete",
                    events=summary.events_scanned,
                    candidates=len(summary.candidates),
                    positions_opened=summary.positions_opened,
                )
                await asyncio.sleep(1800)  # 30 minutes between sweeps
            except Exception as e:
                self.logger.error(f"Error in weather scan: {e}")
                await asyncio.sleep(600)

    async def _run_settlement_backfill(self, db_manager: DatabaseManager, kalshi_client: KalshiClient):
        """
        Background task: settlement-result backfill + market-prior refit.

        Labels the snapshot archive with final YES/NO outcomes (cheap,
        batched market lookups — no LLM cost) and refits the market-prior
        calibration once enough labelled data accumulates. This is the
        learning loop that turns six million collected order books into a
        statistical edge.
        """
        from src.jobs.settlement_backfill import run_settlement_backfill

        interval_seconds = max(
            300,
            int(
                getattr(settings.trading, "result_backfill_interval_minutes", 60) or 60
            )
            * 60,
        )
        while not self.shutdown_event.is_set():
            try:
                summary = await run_settlement_backfill(
                    db_manager=db_manager,
                    kalshi_client=kalshi_client,
                )
                self.logger.info(
                    "Settlement backfill cycle complete",
                    tickers_checked=summary.tickers_checked,
                    settled=summary.settled,
                    pending=summary.pending,
                    model_refit=summary.model_refit,
                    models_active=summary.models_active,
                )
                await asyncio.sleep(interval_seconds)
            except Exception as e:
                self.logger.error(f"Error in settlement backfill: {e}")
                await asyncio.sleep(600)

    async def _run_agent_reviews(self):
        """
        Background task: Claude + ChatGPT second opinions on recent paper trades.

        Advisory only. Enabled with REVIEW_AUTO_ENABLED=true; a reviewer that is
        not set up or fails leaves the trade pending and is asked again later.
        """
        from src.review.job import auto_review_interval_seconds, run_review_cycle

        while not self.shutdown_event.is_set():
            try:
                summary = await run_review_cycle()
                self.logger.info(
                    "Agent review cycle complete",
                    candidates=summary.get("candidates"),
                    reviewed=summary.get("reviewed"),
                    waiting=summary.get("waiting"),
                    reviewers_ready=summary.get("reviewers_ready"),
                )
                await asyncio.sleep(auto_review_interval_seconds())
            except Exception as e:
                self.logger.error(f"Error in agent review cycle: {e}")
                await asyncio.sleep(600)

    async def run(self):
        """Main entry point for the Unified Trading Bot."""
        if self.dashboard_mode:
            await self.run_dashboard_mode()
        else:
            await self.run_trading_mode()


async def main():
    """Main entry point with command line argument parsing."""
    parser = argparse.ArgumentParser(
        description="Unified Trading Bot - Advanced Multi-Strategy Trading System",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python -m src.runtime.unified_bot              # Paper trading mode
  python -m src.runtime.unified_bot --live       # Live trading mode
  python -m src.runtime.unified_bot --dashboard  # Live dashboard mode
  python -m src.runtime.unified_bot --live --log-level DEBUG  # Live mode with debug logs

Recommended: use cli.py for the unified CLI interface.
  python cli.py run                     # AI ensemble (default)
  python cli.py run --live              # Live trading
  python cli.py run --safe-compounder   # Conservative math-only mode

Features:
  - Market Making (40% allocation) - Profit from spreads
  - Directional Trading (50% allocation) - AI predictions with portfolio optimization
  - Arbitrage Detection (10% allocation) - Cross-market opportunities
  - No time restrictions - Trade any deadline with dynamic exits
  - Kelly Criterion portfolio optimization
  - Real-time risk management and rebalancing
  - Cost controls and budget management
        """
    )

    parser.add_argument(
        "--live",
        action="store_true",
        help="Run in LIVE trading mode (default: paper trading)"
    )
    parser.add_argument(
        "--dashboard",
        action="store_true",
        help="Run in live dashboard mode for monitoring"
    )
    parser.add_argument(
        "--log-level",
        type=str,
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Set the logging level (default: INFO)"
    )
    parser.add_argument(
        "--reset-limits",
        action="store_true",
        help="Reset daily AI cost limits and exit (clears exhausted state)"
    )

    args = parser.parse_args()

    # Handle --reset-limits
    if args.reset_limits:
        import glob
        pkl_files = glob.glob("logs/daily_*usage*.pkl")
        if pkl_files:
            for f in pkl_files:
                os.remove(f)
                print(f"Deleted {f}")
            print("Daily AI limits reset. Restart the bot to continue trading.")
        else:
            print("No daily limit files found - limits are already clean.")
        return

    # Setup logging
    setup_logging(log_level=args.log_level)

    # Warn about live mode
    if args.live and not args.dashboard:
        print("WARNING: LIVE TRADING MODE ENABLED")
        print("This will use real money and place actual trades!")
        print("LIVE TRADING MODE CONFIRMED")

    # Create and run the Unified Trading Bot
    bot = UnifiedTradingBot(live_mode=args.live, dashboard_mode=args.dashboard)
    await bot.run()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nUnified Trading Bot stopped by user")
    except Exception as e:
        print(f"Unified Trading Bot error: {e}")
        raise
