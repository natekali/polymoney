"""Main entry point for the Polymarket trading bot.

Supports multiple strategies:
1. News-based alpha trading (default)
2. Arbitrage on 15-minute window markets
3. Advanced profit strategies (spread farming, market making, whale copy, etc.)

Run modes:
- Production: python -m bot.main --live
- Simulation: python -m bot.main --simulate
- Arbitrage only: python -m bot.main --arb-only
- All strategies: python -m bot.main --all-strategies
"""

from __future__ import annotations

import asyncio
import signal
import sys
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import structlog

from bot.config import Settings, validate_startup, get_config_summary
from bot.core import (
    AIDecider,
    ArbitrageBot,
    ArbitrageScanner,
    ArbitrageExecutor,
    MarketMatcher,
    NewsFetcher,
    Trader,
    CapitalManager,
    HealthManager,
    StateMachine,
    StateMachineBotState,
    PositionMonitor,
    ResilienceManager,
    AuditTrail,
    AuditEventType,
    AuditSeverity,
    RiskEnforcer,
    RiskCheckResult,
    RiskViolationType,
)
from bot.core.capital_scaler import CapitalScaler
from bot.utils.portfolio import Portfolio, Trade
from bot.utils.notifications import (
    NotificationManager,
    TelegramNotifier,
    ConsoleNotifier,
    TradeAlert,
)
from bot.utils.telegram_manager import (
    TelegramBotManager,
    BotState,
)
from bot.strategies import (
    StrategyManager,
    StrategyConfig,
    StrategyAllocation,
    SpreadFarmingStrategy,
    MarketMakingStrategy,
    ResolutionFarmingStrategy,
    WhaleCopyStrategy,
    MultiMarketArbStrategy,
    DipBuyingStrategy,
    StrategySelector,
)
from bot.utils.redis_cache import RedisCache

if TYPE_CHECKING:
    from types import FrameType

logger = structlog.get_logger()


class TradingBot:
    """Main trading bot orchestrator with full feature set."""

    def __init__(
        self,
        settings: Settings,
        arb_only: bool = False,
        all_strategies: bool = False,
    ) -> None:
        self.settings = settings
        self.arb_only = arb_only
        self.all_strategies = all_strategies
        self.running = False
        self._paused = False
        self._shutdown_event = asyncio.Event()
        self._daily_trade_count = 0
        self._last_trade_day = ""
        self._market_trade_counts: dict[str, int] = {}
        self._last_health_log: float = 0.0

        # Core components (initialized in start())
        self.news_fetcher: NewsFetcher | None = None
        self.market_matcher: MarketMatcher | None = None
        self.ai_decider: AIDecider | None = None
        self.trader: Trader | None = None

        # Arbitrage components
        self.arb_scanner: ArbitrageScanner | None = None
        self.arb_executor: ArbitrageExecutor | None = None

        # Strategy manager for advanced strategies
        self.strategy_manager: StrategyManager | None = None

        # Capital manager for autonomous operation
        self.capital_manager: CapitalManager | None = None

        # Adaptive capital scaling and strategy selection
        self.capital_scaler: CapitalScaler | None = None
        self.strategy_selector: StrategySelector | None = None

        # Redis cache for state persistence
        self.redis_cache: RedisCache | None = None

        # New autonomous operation components
        self.health_manager: HealthManager | None = None
        self.state_machine: StateMachine | None = None
        self.position_monitor: PositionMonitor | None = None
        self.resilience_manager: ResilienceManager | None = None
        self.audit_trail: AuditTrail | None = None
        self.risk_enforcer: RiskEnforcer | None = None

        # Portfolio and notifications
        self.portfolio = Portfolio(settings.initial_bankroll)
        self.notifications = NotificationManager()

        # Telegram bot manager for control
        self.telegram_manager: TelegramBotManager | None = None
        self._telegram_polling_task: asyncio.Task | None = None

        # Balance refresh interval
        self._last_balance_refresh = 0.0
        self._balance_refresh_interval = 300  # 5 minutes

        # State persistence interval
        self._last_state_save = 0.0
        self._state_save_interval = 300  # 5 minutes (save state periodically)

        # Track actual balance separately (may differ from settings due to validation)
        self._actual_balance = settings.initial_bankroll

        # Strategy rebalancing interval
        self._last_strategy_rebalance = 0.0
        self._strategy_rebalance_interval = settings.rebalance_interval_hours * 3600

    # ==================== BOT CONTROL METHODS ====================

    def request_shutdown(self) -> None:
        """Request graceful shutdown of the bot."""
        if not self.running:
            return  # Already shutting down
        logger.info("Shutdown requested")
        self.running = False
        self._paused = True  # Stop any in-progress trades
        self._shutdown_event.set()

        # Stop strategy manager immediately
        if self.strategy_manager:
            self.strategy_manager._running = False
            self.strategy_manager._shutdown_event.set()

        # Also stop telegram manager polling
        if self.telegram_manager:
            self.telegram_manager._stop_event.set()

    def pause_trading(self) -> None:
        """Pause all trading activity including strategies."""
        logger.info("Trading paused")
        self._paused = True
        if self.trader:
            self.trader.pause()
        # Also pause all strategies to stop wasting resources
        if self.strategy_manager:
            self.strategy_manager.pause_all()

    def resume_trading(self) -> None:
        """Resume trading activity including strategies."""
        logger.info("Trading resumed")
        self._paused = False
        if self.trader:
            self.trader.resume()
        # Resume all paused strategies
        if self.strategy_manager:
            self.strategy_manager.resume_all()

    @property
    def is_paused(self) -> bool:
        """Check if trading is paused."""
        return self._paused

    def get_status(self) -> dict:
        """Get current bot status for Telegram."""
        status = {
            "running": self.running,
            "paused": self._paused,
            "mode": "SIMULATION" if self.settings.simulate else "LIVE",
            "bankroll": self.settings.initial_bankroll,
            "exposure_pct": self.get_exposure_pct(),
            "daily_trades": self._daily_trade_count,
        }

        if self.portfolio:
            portfolio_stats = self.portfolio.get_stats()
            status["realized_pnl"] = portfolio_stats.realized_pnl
            status["open_positions"] = len(self.portfolio.get_open_positions())

        if self.strategy_manager:
            strategy_stats = self.strategy_manager.get_stats()
            status["strategy_pnl"] = strategy_stats.total_pnl
            status["active_strategies"] = strategy_stats.active_strategies

        return status

    def get_total_exposure(self) -> float:
        """Get combined exposure from news trading, arbitrage, and strategies."""
        total = 0.0

        # News trading exposure
        if self.trader:
            total += self.trader.total_exposure * self.settings.initial_bankroll

        # Arbitrage exposure
        if self.arb_executor:
            total += self.arb_executor.get_total_exposure()

        # Strategy manager exposure
        if self.strategy_manager:
            stats = self.strategy_manager.get_stats()
            total += stats.total_exposure

        return total

    def get_exposure_pct(self) -> float:
        """Get total exposure as percentage of bankroll."""
        if self.settings.initial_bankroll <= 0:
            return 1.0
        return self.get_total_exposure() / self.settings.initial_bankroll

    def can_open_position(self, size_usd: float) -> bool:
        """Check if we can open a new position without exceeding limits."""
        current_exposure = self.get_exposure_pct()
        new_exposure = current_exposure + (size_usd / self.settings.initial_bankroll)
        return new_exposure <= self.settings.max_exposure_pct

    async def _refresh_capital(self) -> None:
        """Refresh balance and update bankroll for compounding."""
        if not self.capital_manager:
            return

        try:
            new_balance = await self.capital_manager.refresh_balance()

            if new_balance > 0:
                old_balance = self._actual_balance
                self._actual_balance = new_balance

                # Only update settings if balance is above minimum validation threshold
                if new_balance >= 10.0:
                    try:
                        self.settings.initial_bankroll = new_balance
                    except Exception:
                        pass  # Validation error - keep using _actual_balance

                # CRITICAL: Sync balance AND peak to all executors for accurate drawdown
                peak_balance = self.capital_manager.state.peak_balance
                if self.arb_executor:
                    self.arb_executor.set_current_balance(new_balance)
                if self.trader:
                    # Pass both balance and peak to ensure accurate drawdown calculation
                    self.trader.set_bankroll(new_balance, peak=peak_balance)

                # Log if balance changed significantly
                if abs(new_balance - old_balance) > 0.50:
                    pnl = new_balance - old_balance
                    logger.info(
                        "Balance updated (compounding)",
                        old=f"${old_balance:.2f}",
                        new=f"${new_balance:.2f}",
                        pnl=f"${pnl:+.2f}",
                    )

                    # Notify on Telegram
                    if self.telegram_manager:
                        emoji = "+" if pnl > 0 else ""
                        await self.telegram_manager.send_message(
                            f"Balance Update: ${new_balance:.2f} ({emoji}${pnl:.2f})"
                        )

                # Check if balance is critically low - pause trading
                if new_balance < 5.0 and not self._paused:
                    logger.warning(
                        "CRITICAL: Balance too low, pausing trading",
                        balance=f"${new_balance:.2f}",
                    )
                    self.pause_trading()  # Use method to also pause strategies
                    if self.telegram_manager:
                        await self.telegram_manager.send_message(
                            f"⚠️ <b>AUTO-PAUSED</b>\n\n"
                            f"Balance critically low: ${new_balance:.2f}\n"
                            "Trading paused until balance is restored."
                        )

        except Exception as e:
            logger.error("Failed to refresh capital", error=str(e))

    async def _check_compounding(self) -> None:
        """Check if profits should be compounded and notify.

        Compounding reinvests realized profits to grow capital faster.
        Uses capital_scaler for tier-aware thresholds.
        """
        if not self.capital_manager:
            return

        try:
            # Check if we should compound
            result = self.capital_manager.check_and_compound(self.capital_scaler)

            if result["compounded"]:
                # Update trader bankroll with compounded balance
                if self.trader:
                    self.trader.set_bankroll(
                        result["new_balance"],
                        peak=self.capital_manager.state.peak_balance,
                    )

                # Notify via Telegram
                if self.telegram_manager:
                    tier = "unknown"
                    if self.capital_scaler:
                        tier = self.capital_scaler.get_capital_tier(result["new_balance"])

                    await self.telegram_manager.send_message(
                        f"💰 <b>Profits Compounded</b>\n\n"
                        f"Amount: ${result['amount']:.2f}\n"
                        f"New Balance: ${result['new_balance']:.2f}\n"
                        f"Capital Tier: {tier}\n\n"
                        f"Profits reinvested for faster growth."
                    )

                logger.info(
                    "Compounding complete",
                    amount=f"${result['amount']:.2f}",
                    new_balance=f"${result['new_balance']:.2f}",
                )

        except Exception as e:
            logger.warning("Compounding check failed", error=str(e))

    async def _manage_positions(self) -> dict[str, Any]:
        """Actively manage all open positions - the brain of position management.

        This runs continuously to:
        - Monitor position prices
        - Execute take-profit and stop-loss
        - Close resolved/expired markets
        - Optimize the portfolio

        Returns:
            Summary of actions taken
        """
        actions = {
            "checked": 0,
            "take_profit": 0,
            "stop_loss": 0,
            "resolved": 0,
            "expired": 0,
            "errors": 0,
            "total_pnl": 0.0,
        }

        if not self.trader or not self.market_matcher:
            return actions

        positions = self.trader.get_all_positions()
        if not positions:
            return actions

        # Check all positions with current prices
        position_status = await self.trader.check_position_prices(self.market_matcher)
        actions["checked"] = len(position_status)

        # Process each position
        for market_id, status in position_status.items():
            position = self.trader.get_position(market_id)
            if not position:
                continue

            try:
                if status["should_close"]:
                    reason = status["close_reason"]
                    current_price = status["current_price"]

                    # Execute the exit
                    exit_result = await self.trader.execute_position_exit(
                        market_id, position, current_price, reason
                    )

                    if exit_result["success"]:
                        pnl = exit_result["pnl"]
                        actions["total_pnl"] += pnl

                        # Categorize the action
                        if "take_profit" in reason:
                            actions["take_profit"] += 1
                        elif "stop_loss" in reason:
                            actions["stop_loss"] += 1
                        elif "resolved" in reason:
                            actions["resolved"] += 1
                        elif "expired" in reason or "unavailable" in reason:
                            actions["expired"] += 1

                        # Update portfolio
                        self.portfolio.close_position(market_id, pnl)

                        # Sync capital
                        if self.capital_manager and pnl != 0:
                            self.capital_manager.sync_realized_profit(pnl, source="position_exit")
                            self._actual_balance += pnl

                        # Notify via Telegram
                        if self.telegram_manager:
                            pnl_emoji = "✅" if pnl > 0 else "❌"
                            action_type = reason.split(":")[0].replace("_", " ").title()
                            await self.telegram_manager.send_message(
                                f"{pnl_emoji} <b>Position Closed</b>\n\n"
                                f"<b>Action:</b> {action_type}\n"
                                f"<b>Outcome:</b> {position.outcome}\n"
                                f"<b>Entry:</b> ${position.avg_price:.3f}\n"
                                f"<b>Exit:</b> ${exit_result['filled_price']:.3f}\n"
                                f"<b>P&L:</b> ${pnl:+.2f} ({status['pnl_pct']:+.1f}%)"
                            )

                        logger.info(
                            "Position exit executed",
                            market_id=market_id[:30],
                            reason=reason,
                            pnl=f"${pnl:+.2f}",
                        )
                    else:
                        actions["errors"] += 1
                        logger.warning(
                            "Position exit failed",
                            market_id=market_id[:30],
                            error=exit_result["error"],
                        )

            except Exception as e:
                actions["errors"] += 1
                logger.error(f"Error managing position {market_id[:20]}: {e}")

        # Log summary if any actions taken
        total_actions = actions["take_profit"] + actions["stop_loss"] + actions["resolved"] + actions["expired"]
        if total_actions > 0:
            logger.info(
                "Position management complete",
                take_profit=actions["take_profit"],
                stop_loss=actions["stop_loss"],
                resolved=actions["resolved"],
                expired=actions["expired"],
                total_pnl=f"${actions['total_pnl']:+.2f}",
            )

        return actions

    async def _check_and_close_resolved_positions(self) -> int:
        """Legacy method - now calls _manage_positions for backwards compatibility."""
        result = await self._manage_positions()
        return result["resolved"] + result["expired"]

    def _calculate_resolution_pnl(self, position: Any, market: Any) -> float:
        """Calculate P&L when a market resolves.

        Args:
            position: The position that was held
            market: The resolved market

        Returns:
            P&L in USD
        """
        # If we don't have resolution data, assume breakeven
        if not hasattr(market, 'resolved_outcome') or market.resolved_outcome is None:
            return 0.0

        # Check if our outcome won
        if position.outcome.upper() == market.resolved_outcome.upper():
            # We won - each share pays out $1
            pnl = position.shares * 1.0 - position.size_usd
        else:
            # We lost - shares are worthless
            pnl = -position.size_usd

        return pnl

    def get_current_bankroll(self) -> float:
        """Get current bankroll (with compounding).

        Uses actual balance which may be lower than settings minimum.
        """
        if self.capital_manager and self.capital_manager.state.balance_usdc > 0:
            return self.capital_manager.state.balance_usdc
        return self._actual_balance

    async def _log_health_status(self) -> None:
        """Log periodic health status."""
        import time

        current_time = time.time()

        # Log every 5 minutes
        if current_time - self._last_health_log < 300:
            return

        self._last_health_log = current_time

        # Get current bankroll for accurate exposure calculation
        current_bankroll = self.get_current_bankroll()
        total_exposure_usd = self.get_total_exposure()
        exposure_pct = (total_exposure_usd / current_bankroll * 100) if current_bankroll > 0 else 0

        health = {
            "running": self.running,
            "paused": self._paused,
            "balance": f"${current_bankroll:.2f}",
            "exposure_usd": f"${total_exposure_usd:.2f}",
            "exposure_pct": f"{exposure_pct:.1f}%",
            "daily_trades": self._daily_trade_count,
            "portfolio_pnl": f"${self.portfolio.get_stats().realized_pnl:.2f}",
        }

        if self.trader:
            health["news_positions"] = len(self.trader._positions)
            health["trading_paused"] = self.trader.is_paused
            health["drawdown"] = self.trader.current_drawdown

        if self.arb_executor:
            arb_stats = self.arb_executor.get_stats()
            health["arb_positions"] = arb_stats["open_positions"]
            health["arb_exposure"] = arb_stats["open_exposure_usd"]
            health["arb_pnl"] = arb_stats["total_pnl"]
            health["arb_failed_rollbacks"] = arb_stats["failed_rollbacks"]

        if self.strategy_manager:
            sm_stats = self.strategy_manager.get_stats()
            health["active_strategies"] = sm_stats.active_strategies
            health["strategy_pnl"] = f"${sm_stats.total_pnl:.2f}"

        logger.info("Health status", **health)

    async def _restore_previous_state(self) -> None:
        """Restore state from previous run (stats, P&L tracking)."""
        if not self.redis_cache:
            return

        try:
            # Load persisted stats
            stats = await self.redis_cache.load_stats()
            if stats:
                # Restore realized P&L tracking
                if self.capital_manager and "realized_pnl" in stats:
                    self.capital_manager.state.realized_pnl = float(stats["realized_pnl"])
                    logger.info("Restored realized P&L", pnl=f"${stats['realized_pnl']:.2f}")

                # Restore peak balance
                if self.capital_manager and "peak_balance" in stats:
                    self.capital_manager.state.peak_balance = float(stats["peak_balance"])

                # Update Telegram with restored stats
                if self.telegram_manager:
                    self.telegram_manager.update_portfolio_stats(
                        exposure_pct=self.get_exposure_pct(),
                        realized_pnl=float(stats.get("realized_pnl", 0)),
                        open_positions=len(self.trader._positions) if self.trader else 0,
                        daily_pnl=0.0,  # Daily resets
                        bankroll=self.capital_manager.state.balance_usdc if self.capital_manager else self.settings.initial_bankroll,
                    )
                    logger.info("Telegram stats restored from previous run")

            # Load trade history count
            trades = await self.redis_cache.load_trades(limit=10)
            if trades:
                logger.info("Previous trade history available", recent_count=len(trades))

        except Exception as e:
            logger.warning("Failed to restore previous state", error=str(e))

    async def _save_current_state(self) -> None:
        """Save current state to Redis for persistence across restarts."""
        if not self.redis_cache:
            return

        try:
            # Collect stats to save
            stats = {
                "realized_pnl": self.capital_manager.state.realized_pnl if self.capital_manager else 0,
                "peak_balance": self.capital_manager.state.peak_balance if self.capital_manager else 0,
                "total_trades": self._daily_trade_count,
                "bankroll": self.capital_manager.state.balance_usdc if self.capital_manager else self.settings.initial_bankroll,
            }

            # Add strategy stats if available
            if self.strategy_manager:
                sm_stats = self.strategy_manager.get_stats()
                stats["strategy_pnl"] = sm_stats.total_pnl
                stats["strategy_trades"] = sm_stats.total_trades

            await self.redis_cache.save_stats(stats)
            logger.debug("State saved to Redis")

        except Exception as e:
            logger.warning("Failed to save state", error=str(e))

    async def _initialize_strategies(self) -> None:
        """Initialize all advanced trading strategies with optimized parameters."""
        logger.info("Initializing advanced strategies...")

        self.strategy_manager = StrategyManager(self.settings)

        # Use settings from config for optimized profit
        s = self.settings

        # SPREAD FARMING - High frequency, small profits
        # Targets 1-3% spreads, high volume
        spread_config = StrategyConfig(
            enabled=True,
            max_position_usd=s.spread_position_size * 2,
            min_profit_pct=0.005,  # 0.5% min profit
            params={
                "min_spread_pct": s.spread_min_pct,
                "max_spread_pct": s.spread_max_pct,
                "position_size": s.spread_position_size,
                "max_concurrent_orders": 5,
            },
        )

        # MARKET MAKING - Consistent small profits from spreads
        market_making_config = StrategyConfig(
            enabled=True,
            max_position_usd=s.mm_max_inventory,
            min_profit_pct=0.01,
            params={
                "target_spread": s.mm_target_spread,
                "quote_size": s.mm_quote_size,
                "max_inventory": s.mm_max_inventory,
                "max_markets": 8,  # More markets = more opportunities
                "rebalance_threshold": 0.6,
            },
        )

        # RESOLUTION FARMING - High win rate, near-expiry markets
        resolution_config = StrategyConfig(
            enabled=True,
            max_position_usd=s.resolution_position_size * 2,
            min_profit_pct=0.005,  # Even small profits add up
            params={
                "min_price": s.resolution_min_price,
                "max_price": s.resolution_max_price,
                "position_size": s.resolution_position_size,
                "max_time_to_resolution": 48,  # 48 hours max
                "min_liquidity": 500,
            },
        )

        # WHALE COPY - Follow smart money
        whale_copy_config = StrategyConfig(
            enabled=True,
            max_position_usd=s.whale_max_copy_size * 2,
            min_profit_pct=0.02,
            params={
                "min_whale_winrate": s.whale_min_winrate,
                "copy_ratio": s.whale_copy_ratio,
                "max_copy_size": s.whale_max_copy_size,
                "min_position_size": 200,  # Only copy significant trades
                "cooldown_seconds": 30,  # React quickly
            },
        )

        # MULTI-MARKET ARBITRAGE - Exploit correlated market divergences
        multi_arb_config = StrategyConfig(
            enabled=True,
            max_position_usd=s.multi_arb_position_size * 2,
            min_profit_pct=0.02,
            params={
                "min_divergence": s.multi_arb_min_divergence,
                "max_divergence": s.multi_arb_max_divergence,
                "position_size": s.multi_arb_position_size,
                "min_correlation": 0.6,
            },
        )

        # DIP BUYING - Buy significant drops for recovery
        dip_buying_config = StrategyConfig(
            enabled=True,
            max_position_usd=s.dip_position_size * 3,
            min_profit_pct=0.05,  # Target 5%+ recovery
            params={
                "min_dip_pct": s.dip_min_pct,
                "max_entry_price": s.dip_max_entry_price,
                "position_size": s.dip_position_size,
                "penny_order_price": 0.02,  # 2 cent orders for flash crashes
                "max_penny_orders": 10,
            },
        )

        # Create and register strategies with ADAPTIVE allocations based on capital
        # Priority: 1 = highest priority (fastest turnover)
        # Arbitrage is handled separately (30% exposure via arb_max_position setting)

        # Get current capital for adaptive allocation
        capital = self._actual_balance
        if self.capital_manager:
            capital = self.capital_manager.state.balance_usdc or capital

        # Use capital scaler to determine which strategies to enable
        enabled_strategies = []
        if self.capital_scaler:
            enabled_strategies = self.capital_scaler.get_enabled_strategies(capital)
            tier = self.capital_scaler.get_capital_tier(capital)
            logger.info(
                "Capital-based strategy selection",
                capital=f"${capital:.2f}",
                tier=tier,
                enabled=enabled_strategies,
            )

        # Define all strategies with their configs
        all_strategies = [
            # RESOLUTION FARMING - Fast turnover, markets resolve in hours
            ("resolution_farming", ResolutionFarmingStrategy(self.settings, resolution_config), StrategyAllocation(
                strategy_name="resolution_farm",
                enabled="resolution_farming" in enabled_strategies,
                max_exposure_pct=self.capital_scaler.get_strategy_allocation("resolution_farming", capital) if self.capital_scaler else 0.18,
                priority=1,
                scan_interval_ms=3000,
            )),
            # SPREAD FARMING - Quick in/out trades
            ("spread_farming", SpreadFarmingStrategy(self.settings, spread_config), StrategyAllocation(
                strategy_name="spread_farm",
                enabled="spread_farming" in enabled_strategies,
                max_exposure_pct=self.capital_scaler.get_strategy_allocation("spread_farming", capital) if self.capital_scaler else 0.12,
                priority=2,
                scan_interval_ms=2000,
            )),
            # MARKET MAKING - Constant small profits
            ("market_making", MarketMakingStrategy(self.settings, market_making_config), StrategyAllocation(
                strategy_name="market_making",
                enabled="market_making" in enabled_strategies,
                max_exposure_pct=self.capital_scaler.get_strategy_allocation("market_making", capital) if self.capital_scaler else 0.10,
                priority=2,
                scan_interval_ms=3000,
            )),
            # MULTI-MARKET ARB - Hedged positions
            ("multi_arb", MultiMarketArbStrategy(self.settings, multi_arb_config), StrategyAllocation(
                strategy_name="multi_arb",
                enabled="multi_arb" in enabled_strategies,
                max_exposure_pct=self.capital_scaler.get_strategy_allocation("multi_arb", capital) if self.capital_scaler else 0.10,
                priority=3,
                scan_interval_ms=5000,
            )),
            # WHALE COPY - Slower capital rotation
            ("whale_copy", WhaleCopyStrategy(self.settings, whale_copy_config), StrategyAllocation(
                strategy_name="whale_copy",
                enabled="whale_copy" in enabled_strategies,
                max_exposure_pct=self.capital_scaler.get_strategy_allocation("whale_copy", capital) if self.capital_scaler else 0.05,
                priority=4,
                scan_interval_ms=5000,
            )),
            # DIP BUYING - Opportunistic, slower
            ("dip_buying", DipBuyingStrategy(self.settings, dip_buying_config), StrategyAllocation(
                strategy_name="dip_buying",
                enabled="dip_buying" in enabled_strategies,
                max_exposure_pct=self.capital_scaler.get_strategy_allocation("dip_buying", capital) if self.capital_scaler else 0.05,
                priority=4,
                scan_interval_ms=5000,
            )),
        ]

        # Convert to strategies list (for backward compatibility)
        strategies = [(s, a) for _, s, a in all_strategies]

        for strategy, allocation in strategies:
            self.strategy_manager.register_strategy(strategy, allocation)

        # Start all strategies
        await self.strategy_manager.start_all()

        # If bot is already paused (e.g., low balance), pause strategies immediately
        if self._paused:
            self.strategy_manager.pause_all()
            logger.info("Strategies initialized but paused due to low balance")
        else:
            logger.info(
                "Advanced strategies initialized",
                total=len(strategies),
                enabled=[s.name for s, _ in strategies],
            )

    async def start(self) -> None:
        """Initialize components and start the main loop."""
        mode = "LIVE" if not self.settings.simulate else "SIMULATION"
        if self.all_strategies:
            strategy = "ALL STRATEGIES"
        elif self.arb_only:
            strategy = "ARBITRAGE ONLY"
        else:
            strategy = "NEWS + ARBITRAGE"

        logger.info(
            "Starting trading bot",
            mode=mode,
            strategy=strategy,
            bankroll=f"${self.settings.initial_bankroll:.2f}",
        )

        # Set up notifications
        self.notifications.add_notifier(ConsoleNotifier())
        if self.settings.telegram_bot_token and self.settings.telegram_chat_id:
            telegram = TelegramNotifier(
                self.settings.telegram_bot_token,
                self.settings.telegram_chat_id,
            )
            await telegram.connect()
            self.notifications.add_notifier(telegram)
            logger.info("Telegram notifications enabled")

        # Set up Telegram bot manager for control
        if self.settings.telegram_bot_token and self.settings.telegram_chat_id:
            self.telegram_manager = TelegramBotManager(
                self.settings.telegram_bot_token,
                self.settings.telegram_chat_id,
            )
            self.telegram_manager.set_bot_instance(self)
            await self.telegram_manager.connect()
            self.telegram_manager.update_bot_state(
                BotState.STARTING,
                mode=mode,
            )
            self.telegram_manager.update_strategy(strategy)
            # Initialize bankroll from settings
            self.telegram_manager.update_portfolio_stats(
                exposure_pct=0.0,
                realized_pnl=0.0,
                open_positions=0,
                daily_pnl=0.0,
                bankroll=self.settings.initial_bankroll,
            )
            logger.info("Telegram bot manager enabled")

        # Initialize capital manager for autonomous operation
        self.capital_manager = CapitalManager(self.settings)
        await self.capital_manager.connect()

        # Initialize health manager for API tracking (Story 1.1)
        self.health_manager = HealthManager(self.settings)
        await self.health_manager.start()
        logger.info("Health manager started")

        # Initialize state machine for lifecycle control (Stories 2.1-2.3)
        self.state_machine = StateMachine(self.settings)
        if self.redis_cache:
            self.state_machine.set_redis(self.redis_cache)
            restored = await self.state_machine.restore_state()
            if restored:
                logger.info(
                    "State restored from previous run",
                    state=self.state_machine.get_state().value,
                )

        # Initialize position monitor for autonomous position management (Stories 4.2-4.4)
        self.position_monitor = PositionMonitor(self.settings)

        # Initialize audit trail for logging all operations (Story 2.5)
        self.audit_trail = AuditTrail()
        if self.redis_cache:
            self.audit_trail.set_redis(self.redis_cache)
            await self.audit_trail.load_from_redis(limit=500)
        await self.audit_trail.log_event(
            AuditEventType.STARTUP,
            "Bot starting up",
            AuditSeverity.INFO,
            {"mode": "simulation" if self.settings.simulate else "live"},
        )
        logger.info("Audit trail initialized")

        # Initialize resilience manager for auto-recovery (Stories 1.4, 1.6, 1.7)
        self.resilience_manager = ResilienceManager(self.settings)
        self.resilience_manager.set_health_manager(self.health_manager)
        self.resilience_manager.set_state_machine(self.state_machine)
        await self.resilience_manager.start()
        logger.info("Resilience manager started")

        # Initialize risk enforcer for trade validation (Epic 6 stories)
        self.risk_enforcer = RiskEnforcer(self.settings)
        self.risk_enforcer.set_capital_manager(self.capital_manager)
        self.risk_enforcer.set_audit_trail(self.audit_trail)
        logger.info("Risk enforcer initialized")

        # Initialize adaptive capital scaling and strategy selection
        self.capital_scaler = CapitalScaler(self.settings)
        self.strategy_selector = StrategySelector(self.settings, self.capital_scaler)
        logger.info("Adaptive capital scaling enabled")

        # Update bankroll with actual balance
        actual_balance = self.capital_manager.state.balance_usdc
        if actual_balance > 0:
            # Check if balance is critically low
            if actual_balance < 10.0:
                logger.warning(
                    "CRITICAL: Balance too low to open new trades",
                    balance=f"${actual_balance:.2f}",
                    min_required="$10.00",
                )
                # Don't update settings (would fail validation), but track internally
                self._actual_balance = actual_balance
                self.portfolio = Portfolio(actual_balance)

                # Auto-pause NEW trades, but continue monitoring existing positions
                self._paused = True

                # Notify via Telegram
                if self.telegram_manager:
                    self.telegram_manager.update_portfolio_stats(
                        exposure_pct=0.0,
                        realized_pnl=0.0,
                        open_positions=0,
                        daily_pnl=0.0,
                        bankroll=actual_balance,
                    )
                    await self.telegram_manager.send_message(
                        f"⚠️ <b>MONITOR MODE ACTIVE</b>\n\n"
                        f"Balance: ${actual_balance:.2f}\n"
                        f"Min for new trades: $10.00\n\n"
                        f"<b>Bot will continue to:</b>\n"
                        f"• Monitor existing positions\n"
                        f"• Execute take-profit/stop-loss\n"
                        f"• Close resolved markets\n"
                        f"• Track P&L\n\n"
                        f"New trades paused until balance restored."
                    )
            else:
                # Balance is sufficient - update settings
                self.settings.initial_bankroll = actual_balance
                self._actual_balance = actual_balance
                self.portfolio = Portfolio(actual_balance)
                logger.info(
                    "Using real balance from Polymarket",
                    balance=f"${actual_balance:.2f}",
                )
                # Update Telegram with real balance
                if self.telegram_manager:
                    self.telegram_manager.update_portfolio_stats(
                        exposure_pct=0.0,
                        realized_pnl=0.0,
                        open_positions=0,
                        daily_pnl=0.0,
                        bankroll=actual_balance,
                    )
        else:
            logger.warning(
                "Could not fetch balance, using settings",
                bankroll=f"${self.settings.initial_bankroll:.2f}",
            )
            self._actual_balance = self.settings.initial_bankroll

        # Initialize arbitrage components (always enabled)
        if self.settings.arb_enabled:
            self.arb_scanner = ArbitrageScanner(self.settings)
            self.arb_executor = ArbitrageExecutor(self.settings)
            await self.arb_scanner.connect()
            await self.arb_executor.connect()

            # Set initial balance for position sizing safety
            initial_balance = self.settings.initial_bankroll
            if self.capital_manager:
                initial_balance = self.capital_manager.state.balance_usdc or initial_balance
            self.arb_executor.set_current_balance(initial_balance)

            # Log CLOB availability for arbitrage
            if not self.arb_executor.is_clob_available():
                logger.warning(
                    "⚠️  ARB CLOB CLIENT UNAVAILABLE - Arbitrage execution DISABLED",
                    hint="Scanner will find opportunities but cannot execute",
                )
            else:
                logger.info(
                    "Arbitrage scanner enabled",
                    initial_balance=f"${initial_balance:.2f}",
                    max_position=f"${self.arb_executor.get_safe_max_position():.2f}",
                )

        # Initialize news trading components (unless arb-only mode)
        if not self.arb_only:
            self.news_fetcher = NewsFetcher(self.settings)
            self.news_fetcher.set_notifications(self.notifications)
            self.market_matcher = MarketMatcher(self.settings)
            self.ai_decider = AIDecider(self.settings)
            self.ai_decider.set_notifications(self.notifications)
            self.trader = Trader(self.settings)

            await self.news_fetcher.connect()
            await self.market_matcher.connect()
            await self.trader.connect()

            # Set up state persistence for trader
            if self.redis_cache:
                self.trader.set_redis_cache(self.redis_cache)
                # Load existing positions to prevent duplicates
                loaded_positions = await self.trader.load_existing_positions()
                if loaded_positions > 0:
                    logger.info("Restored positions from previous run", count=loaded_positions)

            logger.info("News trading components initialized")

            # Log CLOB availability status
            if self.trader and not self.trader.is_clob_available():
                logger.warning(
                    "⚠️  CLOB CLIENT UNAVAILABLE - Running in OBSERVATION MODE",
                    hint="Bot will monitor markets but cannot execute trades",
                    fix="Install compatible py-clob-client and py-order-utils",
                )

            # Wire up position monitor with trader and market_matcher
            if self.position_monitor:
                self.position_monitor.set_trader(self.trader)
                self.position_monitor.set_market_matcher(self.market_matcher)
                await self.position_monitor.start()
                logger.info("Position monitor started (60s cycle)")

        # Restore stats from previous run
        await self._restore_previous_state()

        # Initialize advanced strategies (if enabled)
        if self.all_strategies:
            await self._initialize_strategies()

        self.running = True

        # Transition state machine to RUNNING
        if self.state_machine:
            await self.state_machine.start()
            logger.info("State machine transitioned to RUNNING")

        # Update telegram manager state
        if self.telegram_manager:
            self.telegram_manager.update_bot_state(BotState.RUNNING, mode=mode)
            # Connect strategy manager to telegram
            if self.strategy_manager:
                self.telegram_manager.set_strategy_manager(self.strategy_manager)
            # Start Telegram polling in background
            self._telegram_polling_task = asyncio.create_task(self.telegram_manager.start_polling())

        # Run main loop
        await self._run_loop()

    async def _run_loop(self) -> None:
        """Main event loop running all strategies.

        Designed for 24/7 operation with:
        - Automatic error recovery
        - Graceful degradation on failures
        - Health monitoring
        """
        poll_interval = self.settings.poll_interval_ms / 1000.0
        news_interval = self.settings.news_check_interval_s
        arb_interval = self.settings.arb_scan_interval_ms / 1000.0
        strategy_check_interval = 1.0  # Check strategy results every second

        # Adaptive rebalancing interval (default 2 hours)
        rebalance_interval = getattr(self.settings, "rebalance_interval_hours", 2.0) * 3600

        last_news_check = 0.0
        last_arb_scan = 0.0
        last_strategy_check = 0.0
        last_rebalance = 0.0  # Track last rebalancing time
        consecutive_errors = 0
        max_consecutive_errors = 10  # Pause trading after this many errors

        while self.running:
            try:
                current_time = asyncio.get_event_loop().time()

                # Health status logging
                await self._log_health_status()

                # When paused: still manage existing positions (monitor mode)
                if self._paused:
                    logger.debug("Bot paused - running in MONITOR mode")

                    # CRITICAL: Still manage positions even when paused
                    # This allows take-profit, stop-loss, and resolution handling
                    if self.trader and self.market_matcher:
                        await self._manage_positions()

                    # Still process strategy results to track any in-flight trades
                    if self.strategy_manager and current_time - last_strategy_check >= strategy_check_interval:
                        await self._process_strategy_results()
                        last_strategy_check = current_time

                    # Refresh capital periodically (may enable trading if balance restored)
                    if self.capital_manager and current_time - self._last_balance_refresh >= self._balance_refresh_interval:
                        await self._refresh_capital()
                        self._last_balance_refresh = current_time

                        # Auto-resume if balance has recovered
                        new_balance = self.get_current_bankroll()
                        if new_balance >= 10.0 and self._actual_balance >= 10.0 and self._paused:
                            logger.info(
                                "Balance recovered - auto-resuming trading",
                                balance=f"${new_balance:.2f}",
                            )
                            self.resume_trading()  # Use method to also resume strategies
                            if self.telegram_manager:
                                await self.telegram_manager.send_message(
                                    f"✅ <b>Trading Resumed</b>\n\n"
                                    f"Balance recovered: ${new_balance:.2f}\n"
                                    f"Bot is now actively trading."
                                )
                # Check exposure limits
                elif self.get_exposure_pct() >= self.settings.max_exposure_pct:
                    logger.debug("Max exposure reached, skipping trades")
                else:
                    # Arbitrage scanning (high frequency)
                    if self.settings.arb_enabled and current_time - last_arb_scan >= arb_interval:
                        await self._arbitrage_tick()
                        last_arb_scan = current_time

                    # News trading (lower frequency)
                    if not self.arb_only and current_time - last_news_check >= news_interval:
                        await self._news_tick()
                        last_news_check = current_time

                    # Process strategy results (if strategy manager active)
                    if self.strategy_manager and current_time - last_strategy_check >= strategy_check_interval:
                        await self._process_strategy_results()
                        last_strategy_check = current_time

                # Adaptive strategy rebalancing (every 2 hours by default)
                if (
                    self.strategy_manager
                    and getattr(self.settings, "adaptive_rebalance", True)
                    and current_time - last_rebalance >= rebalance_interval
                ):
                    try:
                        # Use strategy selector for intelligent scoring
                        if self.strategy_selector:
                            await self._rebalance_with_selector()
                        else:
                            # Fall back to manager's built-in rebalancing
                            actions = await self.strategy_manager.rebalance_strategies()
                            if any(actions.get(k) for k in ["boosted", "reduced", "disabled"]):
                                logger.info(
                                    "Strategy rebalancing completed",
                                    actions=actions,
                                )
                        last_rebalance = current_time
                    except Exception as e:
                        logger.warning("Strategy rebalancing failed", error=str(e))

                # Refresh balance periodically (every 5 minutes)
                if self.capital_manager and current_time - self._last_balance_refresh >= self._balance_refresh_interval:
                    await self._refresh_capital()
                    self._last_balance_refresh = current_time

                    # Check and compound profits
                    await self._check_compounding()

                    # Also check for resolved positions (adaptive position management)
                    await self._check_and_close_resolved_positions()

                # Save state periodically (every 5 minutes)
                if self.redis_cache and current_time - self._last_state_save >= self._state_save_interval:
                    await self._save_current_state()
                    self._last_state_save = current_time

                # Reset daily counters
                self._check_daily_reset()

                # Update telegram manager with current stats
                if self.telegram_manager:
                    portfolio_stats = self.portfolio.get_stats()
                    strategy_pnl = 0.0
                    strategy_exposure = 0.0
                    if self.strategy_manager:
                        sm_stats = self.strategy_manager.get_stats()
                        strategy_pnl = sm_stats.total_pnl
                        strategy_exposure = sm_stats.total_exposure

                    self.telegram_manager.update_portfolio_stats(
                        exposure_pct=self.get_exposure_pct(),
                        realized_pnl=portfolio_stats.realized_pnl + strategy_pnl,
                        open_positions=len(self.portfolio.get_open_positions()),
                        daily_pnl=self.strategy_manager.get_total_daily_pnl() if self.strategy_manager else 0,
                        bankroll=self.get_current_bankroll(),  # Use live balance
                    )

                # Reset error counter on successful tick
                consecutive_errors = 0

            except Exception as e:
                consecutive_errors += 1
                logger.exception("Error in main loop tick", consecutive_errors=consecutive_errors)

                # Track error in telegram
                if self.telegram_manager:
                    self.telegram_manager.record_error(f"Main loop: {str(e)[:100]}")

                # Notify on repeated errors
                if consecutive_errors % 5 == 0:
                    await self.notifications.notify_error(
                        "Repeated errors in main loop",
                        f"Error #{consecutive_errors}: {str(e)[:100]}",
                    )

                # Auto-pause on too many errors
                if consecutive_errors >= max_consecutive_errors:
                    logger.error(
                        "Too many consecutive errors, auto-pausing trading",
                        count=consecutive_errors,
                    )
                    self.pause_trading()  # Use method to also pause strategies
                    if self.telegram_manager:
                        await self.telegram_manager.send_message(
                            "⚠️ <b>AUTO-PAUSED</b>\n\n"
                            f"Too many errors ({consecutive_errors}). Trading paused.\n"
                            "Use /resume to restart trading."
                        )
                    consecutive_errors = 0  # Reset after pause

            # Check for shutdown
            try:
                await asyncio.wait_for(
                    self._shutdown_event.wait(),
                    timeout=min(poll_interval, arb_interval),
                )
                break
            except asyncio.TimeoutError:
                continue

        await self._cleanup()

    async def _arbitrage_tick(self) -> None:
        """Single arbitrage scan and execution cycle."""
        if not self.arb_scanner or not self.arb_executor:
            return

        try:
            # Track API call
            if self.telegram_manager:
                self.telegram_manager.track_api_call("Polymarket", success=True)

            # Scan for opportunities
            opportunities = await self.arb_scanner.scan_once()

            # Track action
            if self.telegram_manager:
                self.telegram_manager.track_action(
                    "arbitrage_scan", {"opportunities": len(opportunities)}
                )

            if opportunities:
                best = opportunities[0]

                # Calculate potential cost
                cost_per_pair = best.yes_price + best.no_price
                potential_cost = (
                    min(
                        self.settings.arb_max_position,
                        best.liquidity_usd * 0.1,
                    )
                    / cost_per_pair
                    * cost_per_pair
                )

                # Check if we can afford this position
                if not self.can_open_position(potential_cost):
                    logger.debug(
                        "Skipping arbitrage - exposure limit",
                        current_exposure=f"{self.get_exposure_pct():.1%}",
                    )
                    return

                logger.info(
                    "Arbitrage opportunity found",
                    market=best.question[:50],
                    spread=f"{best.spread:.4f}",
                    profit_cents=f"{best.profit_cents:.2f}",
                )

                # Execute if spread is good enough
                if best.spread >= self.settings.arb_min_spread:
                    result = await self.arb_executor.execute(best)

                    # Track API call
                    if self.telegram_manager:
                        self.telegram_manager.track_api_call("Polymarket", success=result.success)

                    # Track action
                    if self.telegram_manager:
                        self.telegram_manager.track_action("trade", {"success": result.success})

                    if result.success and result.position:
                        # Send notification
                        try:
                            await self.notifications.notify_trade(
                                TradeAlert(
                                    market_question=best.question,
                                    outcome="ARBITRAGE (YES+NO)",
                                    size_usd=result.position.total_cost,
                                    price=best.combined_price,
                                    confidence=1.0,  # Arbitrage is guaranteed
                                    reason=f"Spread: {best.spread:.4f}, Expected profit: ${result.position.expected_profit:.2f}",
                                    timestamp=datetime.now(timezone.utc),
                                    simulated=self.settings.simulate,
                                )
                            )
                            logger.info("Trade notification sent", market=best.question[:40])
                        except Exception as e:
                            logger.error("Failed to send trade notification", error=str(e))
                    else:
                        # Log why trade failed
                        logger.warning(
                            "Arbitrage trade failed",
                            error=result.error,
                            state=result.execution_state.value if hasattr(result, 'execution_state') else "unknown",
                        )

            # Check for resolved positions
            resolved = await self.arb_executor.check_resolutions()
            for pos in resolved:
                logger.info(
                    "Arbitrage position resolved",
                    market=pos.question[:40],
                    pnl=f"${pos.actual_pnl:.2f}",
                )
                # Sync capital immediately for fast reinvestment
                if self.capital_manager and pos.actual_pnl != 0:
                    self.capital_manager.sync_realized_profit(pos.actual_pnl, source="arbitrage")
                    # Also update trader bankroll
                    if self.trader:
                        self.trader.update_bankroll(pos.actual_pnl)

            # Update telegram manager portfolio stats (include strategy PnL)
            if self.telegram_manager:
                total_pnl = self.portfolio.get_stats().realized_pnl
                if self.strategy_manager:
                    total_pnl += self.strategy_manager.get_stats().total_pnl
                self.telegram_manager.update_portfolio_stats(
                    exposure_pct=self.get_exposure_pct(),
                    realized_pnl=total_pnl,
                    open_positions=self.arb_executor.get_stats()["open_positions"] if self.arb_executor else 0,
                    daily_pnl=self.strategy_manager.get_total_daily_pnl() if self.strategy_manager else 0,
                    bankroll=self.get_current_bankroll(),  # Use live balance
                )

        except Exception:
            logger.exception("Arbitrage tick failed")
            if self.telegram_manager:
                self.telegram_manager.record_error("Arbitrage tick failed")

    async def _process_strategy_results(self) -> None:
        """Process results from advanced strategies and send notifications."""
        if not self.strategy_manager:
            return

        try:
            # Get pending results from strategy manager
            results = await self.strategy_manager.get_results(timeout=0.1)

            for result in results:
                # Track in telegram manager
                if self.telegram_manager:
                    self.telegram_manager.track_action(
                        "strategy_trade",
                        {
                            "strategy": result.strategy_name,
                            "success": result.success,
                            "profit": result.actual_profit,
                        },
                    )

                    # Send trade alert for successful trades
                    if result.success and result.size_usd > 0:
                        await self.telegram_manager.send_trade_alert(
                            market=result.market_id or "Unknown",
                            outcome=result.outcome or "N/A",
                            size=result.size_usd,
                            price=result.price or 0.0,
                            strategy=result.strategy_name,
                            profit=result.actual_profit,
                        )

                # Record in portfolio
                if result.success and result.actual_profit != 0:
                    self._daily_trade_count += 1

                    # Record in strategy selector for momentum tracking
                    if self.strategy_selector:
                        self.strategy_selector.record_result(
                            result.strategy_name,
                            success=result.actual_profit > 0,
                        )

                    # Sync capital immediately for fast reinvestment
                    if self.capital_manager:
                        self.capital_manager.sync_realized_profit(
                            result.actual_profit, source=result.strategy_name
                        )
                        # Also update trader bankroll
                        if self.trader:
                            self.trader.update_bankroll(result.actual_profit)

                    # Track for logging
                    logger.info(
                        "Strategy trade completed",
                        strategy=result.strategy_name,
                        action=result.action,
                        size=f"${result.size_usd:.2f}",
                        profit=f"${result.actual_profit:.2f}",
                    )

                # Handle errors (skip cooldown messages - they're not real errors)
                if result.error and self.telegram_manager:
                    # Don't count cooldowns, holds, or skips as errors
                    if result.action not in ("cooldown", "hold", "skip"):
                        self.telegram_manager.record_error(
                            f"{result.strategy_name}: {result.error}"
                        )

            # Update telegram portfolio stats
            if self.telegram_manager and results:
                strategy_stats = self.strategy_manager.get_stats()
                self.telegram_manager.update_portfolio_stats(
                    self.get_exposure_pct(),
                    self.portfolio.get_stats().realized_pnl + strategy_stats.total_pnl,
                    strategy_stats.active_strategies,
                )

        except Exception:
            logger.exception("Error processing strategy results")

    async def _rebalance_with_selector(self) -> None:
        """Rebalance strategies using the intelligent strategy selector.

        Scores all strategies and adjusts allocations based on:
        - Win rate history
        - Capital requirements
        - Momentum (hot/cold streaks)
        - Current exposure
        - Rate limit status
        """
        if not self.strategy_manager or not self.strategy_selector:
            return

        try:
            # Get current state
            capital = self.get_current_bankroll()
            current_exposure = self.get_total_exposure()
            max_exposure = capital * self.settings.max_exposure_pct

            # Check if news APIs are available
            news_available = True
            if self.news_fetcher:
                available_sources = self.news_fetcher._get_available_sources()
                news_available = len(available_sources) > 0

            # Get strategy stats
            strategy_stats = self.strategy_manager.get_all_strategy_stats()

            # Score all strategies
            scores = self.strategy_selector.score_strategies(
                strategy_stats=strategy_stats,
                capital=capital,
                current_exposure=current_exposure,
                news_available=news_available,
                max_exposure=max_exposure,
            )

            # Log scoring summary
            logger.info(
                "Strategy scoring complete",
                capital=f"${capital:.2f}",
                scores={s.name: s.score for s in scores},
            )

            # Adjust allocations based on scores
            changes_made = 0
            for score in scores:
                allocation = self.strategy_manager.get_allocation(score.name)
                if not allocation:
                    continue

                should_run = self.strategy_selector.should_run(score.name, score.score)

                # Enable/disable based on score
                if should_run and not allocation.enabled:
                    allocation.enabled = True
                    await self.strategy_manager.start_strategy(score.name)
                    changes_made += 1
                    logger.info(
                        "Enabled strategy based on score",
                        strategy=score.name,
                        score=score.score,
                        reasons=score.reasons[:2],
                    )
                elif not should_run and allocation.enabled:
                    allocation.enabled = False
                    await self.strategy_manager.stop_strategy(score.name)
                    changes_made += 1
                    logger.info(
                        "Disabled strategy due to low score",
                        strategy=score.name,
                        score=score.score,
                        reasons=score.reasons[:2],
                    )

                # Adjust allocation percentage based on score (higher score = more allocation)
                if score.enabled and score.score >= 30:
                    # Scale allocation: score 30-100 maps to 0.5x-1.5x base allocation
                    scale_factor = 0.5 + (score.score - 30) / 70  # 0.5 at 30, 1.5 at 100
                    base_allocation = 0.10  # 10% base
                    new_allocation = min(base_allocation * scale_factor, 0.25)  # Cap at 25%
                    if abs(new_allocation - allocation.max_exposure_pct) > 0.02:
                        allocation.max_exposure_pct = new_allocation
                        changes_made += 1

            if changes_made > 0:
                logger.info(
                    "Strategy rebalancing with selector complete",
                    changes=changes_made,
                )

                # Notify via Telegram
                if self.telegram_manager:
                    summary = self.strategy_selector.get_score_summary(scores)
                    await self.telegram_manager.send_message(
                        f"📊 <b>Strategy Rebalancing</b>\n\n"
                        f"<pre>{summary}</pre>"
                    )

        except Exception as e:
            logger.exception("Error in selector-based rebalancing")

    async def _news_tick(self) -> None:
        """Single iteration of the news trading loop."""
        if not all([self.news_fetcher, self.market_matcher, self.ai_decider, self.trader]):
            return

        assert self.news_fetcher is not None
        assert self.market_matcher is not None
        assert self.ai_decider is not None
        assert self.trader is not None

        # Check if trading is paused
        if self.trader.is_paused:
            logger.debug("Trading paused, skipping tick")
            return

        # Check daily trade limit
        if self._daily_trade_count >= self.settings.max_daily_trades:
            logger.debug("Daily trade limit reached")
            return

        # 1. Fetch new news items
        news_items = await self.news_fetcher.fetch_latest()

        # Track API call and action
        if self.telegram_manager:
            self.telegram_manager.track_api_call("NewsAPI", success=bool(news_items))
            self.telegram_manager.track_action("news_checked")

            # Update standby status in Telegram
            standby_remaining = self.news_fetcher.get_standby_remaining("newsapi")
            self.telegram_manager.update_standby_status("newsapi", standby_remaining)

        if not news_items:
            return

        logger.info("Processing news items", count=len(news_items))

        for news in news_items:
            # 2. Match to markets
            markets = await self.market_matcher.find_markets(news)

            # Track action
            if self.telegram_manager:
                self.telegram_manager.track_action("markets_matched")

            if not markets:
                continue

            # 3. Analyze each market and find best opportunity
            for market in markets[:5]:  # Limit markets per news item
                # Check per-market trade limit
                if (
                    self._market_trade_counts.get(market.id, 0)
                    >= self.settings.max_trades_per_market
                ):
                    continue

                # Get AI decision
                decision = await self.ai_decider.analyze(news, market)

                # Track API call (success = not an error, "pass" is still a valid response)
                if self.telegram_manager:
                    # API call is successful unless the reason indicates an actual error
                    api_success = not decision.reason.startswith("Error:")
                    self.telegram_manager.track_api_call("DeepSeek", success=api_success)
                    self.telegram_manager.track_action("ai_analysis")

                if decision.decision == "pass":
                    continue

                # Check confidence threshold
                if decision.confidence < self.settings.min_confidence:
                    logger.debug(
                        "Skipping low confidence",
                        confidence=decision.confidence,
                        threshold=self.settings.min_confidence,
                    )
                    continue

                # 4. Execute trade
                result = await self.trader.execute(market, decision)

                # Track API call
                if self.telegram_manager:
                    self.telegram_manager.track_api_call("Polymarket", success=result.success)

                if result.success:
                    # Track action
                    if self.telegram_manager:
                        self.telegram_manager.track_action("trade", {"success": True})

                    # Update counters
                    self._daily_trade_count += 1
                    self._market_trade_counts[market.id] = (
                        self._market_trade_counts.get(market.id, 0) + 1
                    )

                    # Record in portfolio
                    trade = Trade(
                        id=result.order_id or f"trade-{self._daily_trade_count}",
                        market_id=market.id,
                        market_question=market.question,
                        outcome="Yes" if decision.decision == "yes" else "No",
                        side="buy",
                        size_usd=result.filled_size,
                        price=result.avg_fill_price,
                        shares=result.filled_size / result.avg_fill_price
                        if result.avg_fill_price
                        else 0,
                        timestamp=datetime.now(timezone.utc),
                        simulated=self.settings.simulate,
                    )
                    self.portfolio.record_trade(trade)

                    # Send notification with portfolio stats update
                    alert = TradeAlert(
                        market_question=market.question,
                        outcome=trade.outcome,
                        size_usd=result.filled_size,
                        price=result.avg_fill_price,
                        confidence=decision.confidence,
                        reason=decision.reason,
                        timestamp=datetime.now(timezone.utc),
                        simulated=self.settings.simulate,
                    )
                    await self.notifications.notify_trade(alert)

                    # Update telegram manager portfolio stats
                    if self.telegram_manager:
                        self.telegram_manager.update_portfolio_stats(
                            self.get_exposure_pct(),
                            self.portfolio.get_stats().realized_pnl,
                            len(self.trader._positions) if self.trader else 0,
                        )
                else:
                    # Track failed action
                    if self.telegram_manager:
                        self.telegram_manager.track_action("trade", {"success": False})
                        self.telegram_manager.record_error(
                            f"Trade execution failed: {market.question[:50]}"
                        )

    def _check_daily_reset(self) -> None:
        """Reset daily counters at midnight UTC."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self._last_trade_day:
            if self._last_trade_day:  # Not first run
                # Send daily summary
                asyncio.create_task(self._send_daily_summary())

            self._daily_trade_count = 0
            self._market_trade_counts.clear()
            self._last_trade_day = today
            logger.info("Daily counters reset", date=today)

    async def _send_daily_summary(self) -> None:
        """Send daily performance summary."""
        try:
            stats = self.portfolio.get_stats()
            await self.notifications.notify_summary(stats)
        except Exception as e:
            logger.warning("Failed to send daily summary", error=str(e))

    async def _cleanup(self) -> None:
        """Clean up resources on shutdown."""
        logger.info("Shutting down...")

        # Transition state machine to STOPPING
        if self.state_machine:
            try:
                await self.state_machine.stop("shutdown_requested")
            except Exception as e:
                logger.warning("Error transitioning state machine", error=str(e))

        # Stop position monitor
        if self.position_monitor:
            logger.info("Stopping position monitor...")
            await self.position_monitor.stop()
            monitor_stats = self.position_monitor.get_stats()
            logger.info("Position monitor stats", **monitor_stats)

        # Stop resilience manager
        if self.resilience_manager:
            logger.info("Stopping resilience manager...")
            await self.resilience_manager.stop()
            resilience_stats = self.resilience_manager.get_stats()
            logger.info("Resilience stats", **resilience_stats)

        # Stop health manager
        if self.health_manager:
            logger.info("Stopping health manager...")
            await self.health_manager.stop()
            health_status = self.health_manager.get_health_status()
            logger.info("Final health status", system_healthy=health_status["system_healthy"])

        # Log shutdown to audit trail
        if self.audit_trail:
            await self.audit_trail.log_event(
                AuditEventType.SHUTDOWN,
                "Bot shutting down",
                AuditSeverity.INFO,
                {"reason": "user_requested"},
            )
            audit_stats = self.audit_trail.get_stats()
            logger.info("Audit trail stats", **audit_stats)

        # Save final state to Redis before cleanup
        if self.redis_cache:
            logger.info("Saving final state to Redis...")
            await self._save_current_state()

        # Cancel Telegram polling task
        if self._telegram_polling_task and not self._telegram_polling_task.done():
            logger.info("Cancelling Telegram polling task...")
            self._telegram_polling_task.cancel()
            try:
                await self._telegram_polling_task
            except asyncio.CancelledError:
                logger.info("Telegram polling task cancelled")

        # Stop strategy manager
        if self.strategy_manager:
            logger.info("Stopping strategy manager...")
            await self.strategy_manager.stop_all()
            strategy_stats = self.strategy_manager.get_stats()
            logger.info(
                "Final strategy stats",
                total_strategies=strategy_stats.total_strategies,
                total_trades=strategy_stats.total_trades,
                total_pnl=f"${strategy_stats.total_pnl:.2f}",
            )

        # Log final stats
        if self.trader:
            stats = self.trader.get_stats()
            logger.info("Final trading stats", **stats)

        if self.arb_executor:
            arb_stats = self.arb_executor.get_stats()
            logger.info("Final arbitrage stats", **arb_stats)

        # Log portfolio stats
        portfolio_stats = self.portfolio.get_stats()
        total_pnl = portfolio_stats.realized_pnl
        if self.strategy_manager:
            total_pnl += self.strategy_manager.get_stats().total_pnl
        logger.info(
            "Final portfolio stats",
            pnl=f"${total_pnl:.2f}",
            win_rate=f"{portfolio_stats.win_rate:.1%}",
            trades=portfolio_stats.total_trades,
        )

        # Disconnect components
        if self.news_fetcher:
            await self.news_fetcher.disconnect()
        if self.market_matcher:
            await self.market_matcher.disconnect()
        if self.trader:
            await self.trader.disconnect()
        if self.arb_scanner:
            await self.arb_scanner.disconnect()
        if self.arb_executor:
            await self.arb_executor.disconnect()
        if self.capital_manager:
            # Log final capital stats
            logger.info("Final capital stats", **self.capital_manager.get_stats())
            await self.capital_manager.disconnect()

        # Disconnect all notifications (including Telegram)
        await self.notifications.disconnect_all()

        # Stop telegram manager
        if self.telegram_manager:
            self.telegram_manager.update_bot_state(BotState.STOPPED)
            await self.telegram_manager.stop()
            try:
                await self.telegram_manager.disconnect()
            except Exception as e:
                logger.warning("Error disconnecting Telegram manager", error=str(e))

        # Disconnect Redis
        if self.redis_cache:
            await self.redis_cache.disconnect()

        # Complete state machine shutdown
        if self.state_machine:
            try:
                await self.state_machine.complete_shutdown()
            except Exception as e:
                logger.warning("Error completing state machine shutdown", error=str(e))

        logger.info("Shutdown complete")


def _setup_signal_handlers(bot: TradingBot) -> None:
    """Set up signal handlers for graceful shutdown."""
    shutdown_count = [0]  # Mutable to track in closure

    def handler(signum: int, frame: FrameType | None) -> None:
        shutdown_count[0] += 1

        if shutdown_count[0] == 1:
            logger.info("Received shutdown signal - stopping gracefully...", signal=signum)
            bot.request_shutdown()
        elif shutdown_count[0] == 2:
            logger.warning("Second CTRL+C - forcing immediate shutdown...")
            bot.request_shutdown()
            # Force stop strategies
            if bot.strategy_manager and bot.strategy_manager._running:
                bot.strategy_manager._running = False
                bot.strategy_manager._shutdown_event.set()
        else:
            logger.error("Third CTRL+C - force exit!")
            import os
            os._exit(1)

    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)


def _configure_logging(level: str = "INFO") -> None:
    """Configure structured logging."""
    import logging

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.UnicodeDecoder(),
            structlog.dev.ConsoleRenderer()
            if sys.stdout.isatty()
            else structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    logging.basicConfig(
        format="%(message)s",
        level=getattr(logging, level.upper()),
    )


async def _async_main(
    settings: Settings,
    arb_only: bool = False,
    all_strategies: bool = False,
) -> None:
    """Async entry point."""
    bot = TradingBot(settings, arb_only=arb_only, all_strategies=all_strategies)
    _setup_signal_handlers(bot)
    await bot.start()


def _check_vpn() -> dict | None:
    """Check if VPN is active by verifying IP location.

    Returns IP info dict if VPN detected, None if check failed.
    Blocks trading if running from certain countries without VPN.
    Designed to work with ProtonVPN and other common VPN providers.
    """
    import urllib.request
    import json

    # Countries where user likely lives - need VPN to trade safely
    blocked_countries = {"US", "FR", "IL"}

    # Countries commonly used by ProtonVPN/VPN servers - assume safe
    safe_vpn_countries = {"NL", "CH", "SE", "IS", "RO", "SG", "JP", "GB", "DE", "CA", "AU"}

    try:
        with urllib.request.urlopen("https://ipinfo.io/json", timeout=10) as response:
            data = json.loads(response.read().decode())

            country = data.get("country", "??")
            city = data.get("city", "Unknown")
            org = data.get("org", "Unknown")
            ip = data.get("ip", "Unknown")

            # Check if likely VPN by provider keywords (expanded for ProtonVPN servers)
            vpn_keywords = [
                # VPN providers
                "proton", "nord", "express", "surfshark", "mullvad", "pia", "cyberghost",
                # Common VPN datacenter providers (ProtonVPN uses these)
                "worldstream", "m247", "datacamp", "leaseweb", "i3d", "serverius",
                "ovh", "hetzner", "vultr", "digitalocean", "linode", "choopa",
                "quadranet", "psychz", "cogent", "telia", "level3", "zayo",
                # Generic hosting indicators
                "hosting", "server", "datacenter", "cloud", "vps"
            ]
            is_vpn = any(kw in org.lower() for kw in vpn_keywords)

            # If not detected by provider but in a safe VPN country (not user's home), assume VPN
            if not is_vpn and country in safe_vpn_countries and country not in blocked_countries:
                is_vpn = True

            logger.info(
                "Network check",
                ip=ip,
                country=country,
                city=city,
                provider=org[:40],
                vpn_detected=is_vpn,
            )

            # Only block if in a blocked country AND no VPN detected
            if country in blocked_countries and not is_vpn:
                logger.warning(
                    "⚠️  VPN NOT DETECTED - Running from blocked country!",
                    country=country,
                )
                print(f"\n[WARNING] You appear to be in {country} without VPN!")
                print("    For safety, enable your VPN before live trading.")
                print("    Current IP:", ip)
                print("    Provider:", org)
                print("\n    ProtonVPN users: Connect to any non-US server")
                confirm = input("\n    Type 'CONTINUE ANYWAY' to proceed without VPN: ")
                if confirm.strip() != "CONTINUE ANYWAY":
                    print("    Aborting. Please enable VPN and try again.")
                    sys.exit(1)

            return data

    except Exception as e:
        logger.warning("Could not verify VPN status", error=str(e))
        print(f"\n[WARNING] Could not verify VPN status: {e}")
        print("    Proceeding anyway - ensure VPN is enabled!")
        return None


def run(arb_only: bool = False, all_strategies: bool = False) -> None:
    """Run the bot in production mode."""
    settings = Settings()
    # CRITICAL: Set simulate to False for live trading
    settings.simulate = False

    # Verify the setting was applied
    if settings.simulate:
        print("\n[ERROR] Failed to set live mode! simulate is still True")
        print("   This is a critical error. Exiting.")
        sys.exit(1)

    print("\n[LIVE MODE CONFIRMED] simulate =", settings.simulate)

    _configure_logging(settings.log_level)

    # Validate configuration at startup (Story 1.5)
    print("\n[CONFIG VALIDATION] Validating configuration...")
    validate_startup(settings)
    config_summary = get_config_summary(settings)
    logger.info("Configuration summary", **config_summary)

    # Check VPN before live trading
    print("\n[VPN CHECK] Checking VPN status...")
    ip_info = _check_vpn()
    if ip_info:
        print(f"[OK] Connected via: {ip_info.get('city', '?')}, {ip_info.get('country', '?')}")
        print(f"   Provider: {ip_info.get('org', 'Unknown')[:50]}")
        print()

    if all_strategies:
        strategy = "ALL STRATEGIES"
    elif arb_only:
        strategy = "ARBITRAGE ONLY"
    else:
        strategy = "NEWS + ARBITRAGE"

    logger.info(
        "Starting Polymarket Bot",
        mode="LIVE",
        strategy=strategy,
    )

    # Use uvloop on Unix for better performance
    # On Windows, use WindowsSelectorEventLoopPolicy to avoid issues
    if sys.platform == "win32":
        # Windows: Use selector event loop for better compatibility
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        logger.info("Using WindowsSelectorEventLoopPolicy for Windows")
    else:
        try:
            import uvloop

            uvloop.install()
            logger.info("Using uvloop")
        except ImportError:
            pass

    asyncio.run(_async_main(settings, arb_only=arb_only, all_strategies=all_strategies))


def simulate(arb_only: bool = False, all_strategies: bool = False) -> None:
    """Run the bot in simulation mode."""
    settings = Settings()
    _configure_logging(settings.log_level)

    # Validate configuration at startup (Story 1.5)
    validate_startup(settings)
    config_summary = get_config_summary(settings)
    logger.info("Configuration summary", **config_summary)

    if all_strategies:
        strategy = "ALL STRATEGIES"
    elif arb_only:
        strategy = "ARBITRAGE ONLY"
    else:
        strategy = "NEWS + ARBITRAGE"

    logger.info(
        "Starting Polymarket Bot in SIMULATION mode",
        strategy=strategy,
    )

    # Use uvloop on Unix for better performance
    # On Windows, use WindowsSelectorEventLoopPolicy to avoid issues
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        logger.info("Using WindowsSelectorEventLoopPolicy for Windows")
    else:
        try:
            import uvloop

            uvloop.install()
        except ImportError:
            pass

    asyncio.run(_async_main(settings, arb_only=arb_only, all_strategies=all_strategies))


def main() -> None:
    """CLI entry point."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Polymarket Trading Bot - Multi-Strategy Trading Platform",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python -m bot.main --simulate           # Run in simulation mode (news + arb)
  python -m bot.main --live               # Run in production (requires confirmation)
  python -m bot.main --simulate --arb     # Arbitrage only in simulation
  python -m bot.main --simulate --all     # All strategies in simulation
  python -m bot.main --live --all         # All strategies in production

Strategies:
  Default (news + arb):
    - News-based alpha trading
    - Single-market arbitrage on 15-minute windows

  All strategies (--all):
    - Spread farming (micro-spreads)
    - Market making (two-sided quotes)
    - Resolution farming (near-resolved markets)
    - Whale copy trading
    - Multi-market arbitrage
    - Dip buying

Environment Variables:
  POLYGON_PRIVATE_KEY   Your Polygon wallet private key
  DEEPSEEK_API_KEY      DeepSeek API key for AI decisions
  NEWS_API_KEY          NewsAPI key for news fetching
  TELEGRAM_BOT_TOKEN    (Optional) Telegram bot token for control
  TELEGRAM_CHAT_ID      (Optional) Telegram chat ID for control
        """,
    )

    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument(
        "--simulate",
        "-s",
        action="store_true",
        help="Run in simulation mode (no real trades)",
    )
    mode_group.add_argument(
        "--live",
        "-l",
        action="store_true",
        help="Run in live trading mode (REAL MONEY)",
    )

    strategy_group = parser.add_mutually_exclusive_group()
    strategy_group.add_argument(
        "--arb",
        "--arb-only",
        action="store_true",
        dest="arb_only",
        help="Run arbitrage strategy only (no news trading)",
    )
    strategy_group.add_argument(
        "--all",
        "--all-strategies",
        action="store_true",
        dest="all_strategies",
        help="Run ALL profit strategies (spread farming, market making, etc.)",
    )

    parser.add_argument(
        "--bankroll",
        type=float,
        default=None,
        help="Override initial bankroll (USD)",
    )

    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        help="Logging level",
    )

    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Skip confirmation prompt for live trading (use in scripts/services)",
    )

    args = parser.parse_args()

    # Determine strategy description
    if args.all_strategies:
        strategy_desc = "ALL STRATEGIES (spread farming, market making, whale copy, etc.)"
    elif args.arb_only:
        strategy_desc = "ARBITRAGE ONLY"
    else:
        strategy_desc = "NEWS + ARBITRAGE"

    if args.live:
        print("\n" + "=" * 60)
        print("WARNING: LIVE TRADING MODE")
        print("=" * 60)
        print("\nYou are about to run in LIVE mode with REAL MONEY!")
        print("This will execute real trades on Polymarket.\n")
        print("Strategy:", strategy_desc)
        print()

        if args.yes:
            print("Confirmation skipped (--yes flag provided)")
        else:
            confirm = input("Type 'YES I UNDERSTAND THE RISKS' to continue: ")
            if confirm != "YES I UNDERSTAND THE RISKS":
                print("\nAborted. Use --simulate for testing.")
                sys.exit(1)

        print("\nStarting live trading...")
        run(arb_only=args.arb_only, all_strategies=args.all_strategies)
    else:
        simulate(arb_only=args.arb_only, all_strategies=args.all_strategies)


if __name__ == "__main__":
    main()
