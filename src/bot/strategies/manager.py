"""Strategy Manager.

Orchestrates all trading strategies, managing lifecycle, scheduling,
and resource allocation across strategies.

Features:
- Start/stop/pause individual strategies
- Monitor performance and adjust allocations
- Aggregate statistics
- Telegram integration for control
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import structlog

from bot.strategies.base import (
    BaseStrategy,
    StrategyConfig,
    StrategyResult,
    StrategyState,
    StrategyStats,
)

if TYPE_CHECKING:
    from bot.config import Settings

logger = structlog.get_logger()


@dataclass
class StrategyAllocation:
    """Resource allocation for a strategy."""

    strategy_name: str
    enabled: bool = True
    max_exposure_pct: float = 0.1  # Max 10% of bankroll
    priority: int = 1  # Higher = more priority
    scan_interval_ms: int = 5000


@dataclass
class ManagerStats:
    """Aggregated statistics across all strategies."""

    total_strategies: int = 0
    active_strategies: int = 0
    total_trades: int = 0
    total_pnl: float = 0.0
    total_exposure: float = 0.0
    best_strategy: str = ""
    worst_strategy: str = ""
    last_trade_time: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "total_strategies": self.total_strategies,
            "active_strategies": self.active_strategies,
            "total_trades": self.total_trades,
            "total_pnl": f"${self.total_pnl:.2f}",
            "total_exposure": f"${self.total_exposure:.2f}",
            "best_strategy": self.best_strategy,
            "worst_strategy": self.worst_strategy,
        }


class StrategyManager:
    """Manages and orchestrates all trading strategies."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._strategies: dict[str, BaseStrategy] = {}
        self._allocations: dict[str, StrategyAllocation] = {}
        self._running = False
        self._shutdown_event = asyncio.Event()
        self._tasks: dict[str, asyncio.Task] = {}

        # Results queue for notification
        self._results_queue: asyncio.Queue[StrategyResult] = asyncio.Queue()

        # Track daily performance
        self._daily_pnl: dict[str, float] = {}
        self._last_day = ""

    def register_strategy(
        self, strategy: BaseStrategy, allocation: StrategyAllocation | None = None
    ) -> None:
        """Register a strategy with the manager."""
        name = strategy.name

        if name in self._strategies:
            logger.warning(f"Strategy {name} already registered, replacing")

        self._strategies[name] = strategy
        self._allocations[name] = allocation or StrategyAllocation(strategy_name=name)
        self._daily_pnl[name] = 0.0

        logger.info(
            f"Registered strategy: {name}",
            enabled=self._allocations[name].enabled,
            max_exposure=f"{self._allocations[name].max_exposure_pct:.0%}",
        )

    def unregister_strategy(self, name: str) -> None:
        """Unregister a strategy."""
        if name in self._strategies:
            del self._strategies[name]
            del self._allocations[name]
            if name in self._daily_pnl:
                del self._daily_pnl[name]
            logger.info(f"Unregistered strategy: {name}")

    def get_strategy(self, name: str) -> BaseStrategy | None:
        """Get a strategy by name."""
        return self._strategies.get(name)

    def get_all_strategies(self) -> dict[str, BaseStrategy]:
        """Get all registered strategies."""
        return self._strategies.copy()

    def get_enabled_strategies(self) -> list[BaseStrategy]:
        """Get all enabled strategies."""
        return [
            s for name, s in self._strategies.items() if self._allocations[name].enabled
        ]

    async def start_all(self) -> None:
        """Start all enabled strategies."""
        logger.info("Starting strategy manager")
        self._running = True

        for name, strategy in self._strategies.items():
            allocation = self._allocations[name]

            if allocation.enabled:
                try:
                    await strategy.start()
                    self._tasks[name] = asyncio.create_task(
                        self._run_strategy_loop(name, strategy, allocation)
                    )
                except Exception as e:
                    logger.error(f"Failed to start {name}: {e}")

        logger.info(
            "Strategy manager started",
            active=len([s for s in self._strategies.values() if s.is_running]),
        )

    async def stop_all(self) -> None:
        """Stop all strategies."""
        logger.info("Stopping strategy manager")
        self._running = False
        self._shutdown_event.set()

        # Cancel all tasks
        for name, task in self._tasks.items():
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        # Stop all strategies
        for strategy in self._strategies.values():
            try:
                await strategy.stop()
            except Exception as e:
                logger.warning(f"Error stopping {strategy.name}: {e}")

        self._tasks.clear()
        logger.info("Strategy manager stopped")

    async def start_strategy(self, name: str) -> bool:
        """Start a specific strategy."""
        if name not in self._strategies:
            logger.warning(f"Strategy {name} not found")
            return False

        strategy = self._strategies[name]
        allocation = self._allocations[name]

        if strategy.is_running:
            logger.warning(f"Strategy {name} already running")
            return True

        try:
            await strategy.start()
            allocation.enabled = True

            # Start the loop task
            self._tasks[name] = asyncio.create_task(
                self._run_strategy_loop(name, strategy, allocation)
            )

            logger.info(f"Started strategy: {name}")
            return True

        except Exception as e:
            logger.error(f"Failed to start {name}: {e}")
            return False

    async def stop_strategy(self, name: str) -> bool:
        """Stop a specific strategy."""
        if name not in self._strategies:
            return False

        strategy = self._strategies[name]
        allocation = self._allocations[name]

        if not strategy.is_running and strategy.state != StrategyState.PAUSED:
            return True

        # Cancel task
        if name in self._tasks:
            self._tasks[name].cancel()
            try:
                await self._tasks[name]
            except asyncio.CancelledError:
                pass
            del self._tasks[name]

        # Stop strategy
        await strategy.stop()
        allocation.enabled = False

        logger.info(f"Stopped strategy: {name}")
        return True

    def pause_strategy(self, name: str) -> bool:
        """Pause a strategy."""
        if name in self._strategies:
            self._strategies[name].pause()
            return True
        return False

    def resume_strategy(self, name: str) -> bool:
        """Resume a strategy."""
        if name in self._strategies:
            self._strategies[name].resume()
            return True
        return False

    def pause_all(self) -> int:
        """Pause all running strategies.

        Returns:
            Number of strategies paused
        """
        count = 0
        for name, strategy in self._strategies.items():
            if strategy.state == StrategyState.RUNNING:
                strategy.pause()
                count += 1
        if count > 0:
            logger.info(f"Paused {count} strategies")
        return count

    def resume_all(self) -> int:
        """Resume all paused strategies.

        Returns:
            Number of strategies resumed
        """
        count = 0
        for name, strategy in self._strategies.items():
            if strategy.state == StrategyState.PAUSED:
                strategy.resume()
                count += 1
        if count > 0:
            logger.info(f"Resumed {count} strategies")
        return count

    async def _run_strategy_loop(
        self, name: str, strategy: BaseStrategy, allocation: StrategyAllocation
    ) -> None:
        """Run a strategy's main loop."""
        interval = allocation.scan_interval_ms / 1000.0

        # Loop continues while manager is running AND strategy is not stopped
        # (paused strategies stay in loop but skip execution)
        while self._running and strategy.state != StrategyState.STOPPED:
            try:
                # Skip execution if strategy is paused (but keep loop alive)
                if strategy.state == StrategyState.PAUSED:
                    # Wait and check again
                    await asyncio.sleep(interval)
                    continue

                # Only execute if actually running
                if strategy.state != StrategyState.RUNNING:
                    await asyncio.sleep(interval)
                    continue

                # Check exposure limits
                current_exposure = strategy.get_exposure()
                max_exposure = self.settings.initial_bankroll * allocation.max_exposure_pct

                if current_exposure >= max_exposure:
                    logger.debug(f"{name}: Max exposure reached, skipping tick")
                else:
                    # Run strategy tick
                    results = await strategy.tick()

                    for result in results:
                        # Track PnL
                        if result.success:
                            self._daily_pnl[name] = (
                                self._daily_pnl.get(name, 0) + result.actual_profit
                            )

                        # Put in queue for notifications
                        await self._results_queue.put(result)

            except Exception as e:
                logger.exception(f"Error in {name} loop")

            # Wait for next iteration or shutdown
            try:
                await asyncio.wait_for(self._shutdown_event.wait(), timeout=interval)
                break  # Shutdown requested
            except asyncio.TimeoutError:
                continue

    def set_allocation(self, name: str, allocation: StrategyAllocation) -> None:
        """Update allocation for a strategy."""
        if name in self._strategies:
            self._allocations[name] = allocation
            logger.info(f"Updated allocation for {name}")

    def get_stats(self) -> ManagerStats:
        """Get aggregated statistics."""
        stats = ManagerStats()

        stats.total_strategies = len(self._strategies)
        stats.active_strategies = len(
            [s for s in self._strategies.values() if s.is_running]
        )

        best_pnl = float("-inf")
        worst_pnl = float("inf")

        for name, strategy in self._strategies.items():
            s_stats = strategy.stats
            stats.total_trades += s_stats.trades_total
            stats.total_pnl += s_stats.realized_pnl
            stats.total_exposure += strategy.get_exposure()

            if s_stats.realized_pnl > best_pnl:
                best_pnl = s_stats.realized_pnl
                stats.best_strategy = name

            if s_stats.realized_pnl < worst_pnl:
                worst_pnl = s_stats.realized_pnl
                stats.worst_strategy = name

            if s_stats.last_trade_time:
                if (
                    stats.last_trade_time is None
                    or s_stats.last_trade_time > stats.last_trade_time
                ):
                    stats.last_trade_time = s_stats.last_trade_time

        return stats

    def get_strategy_stats(self, name: str) -> StrategyStats | None:
        """Get stats for a specific strategy."""
        if name in self._strategies:
            return self._strategies[name].stats
        return None

    def get_all_strategy_stats(self) -> dict[str, StrategyStats]:
        """Get stats for all strategies."""
        return {name: s.stats for name, s in self._strategies.items()}

    async def get_results(self, timeout: float = 1.0) -> list[StrategyResult]:
        """Get pending results from the queue."""
        results = []

        while True:
            try:
                result = await asyncio.wait_for(
                    self._results_queue.get(), timeout=timeout
                )
                results.append(result)
            except asyncio.TimeoutError:
                break

        return results

    def _check_daily_reset(self) -> None:
        """Reset daily counters."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self._last_day:
            self._daily_pnl = {name: 0.0 for name in self._strategies}
            self._last_day = today

    def get_daily_pnl(self) -> dict[str, float]:
        """Get daily PnL by strategy."""
        self._check_daily_reset()
        return self._daily_pnl.copy()

    def get_total_daily_pnl(self) -> float:
        """Get total daily PnL."""
        self._check_daily_reset()
        return sum(self._daily_pnl.values())

    def get_status_summary(self) -> str:
        """Get a formatted status summary."""
        stats = self.get_stats()
        lines = [
            "Strategy Manager Status",
            "",
            f"Active: {stats.active_strategies}/{stats.total_strategies}",
            f"Total P&L: ${stats.total_pnl:.2f}",
            f"Today: ${self.get_total_daily_pnl():.2f}",
            f"Exposure: ${stats.total_exposure:.2f}",
            f"Total Trades: {stats.total_trades}",
            "",
            "Strategies:",
        ]

        for name, strategy in self._strategies.items():
            alloc = self._allocations[name]
            s_stats = strategy.stats
            state_emoji = {
                StrategyState.RUNNING: "[ON]",
                StrategyState.PAUSED: "[PAUSE]",
                StrategyState.STOPPED: "[OFF]",
                StrategyState.ERROR: "[ERR]",
            }.get(strategy.state, "[?]")

            lines.append(
                f"  {state_emoji} {name}: "
                f"${s_stats.realized_pnl:.2f} "
                f"({s_stats.win_rate:.0%} WR)"
            )

        return "\n".join(lines)

    async def rebalance_strategies(self) -> dict[str, Any]:
        """Adaptively rebalance strategy allocations based on performance.

        This implements the "smart strategies adopter" approach:
        - Strategies with high win rates get more capital
        - Strategies with low win rates get less or disabled
        - Ensures best-performing strategies can compound faster

        Returns:
            Dict with rebalancing actions taken
        """
        if not getattr(self.settings, "adaptive_rebalance", True):
            return {"skipped": "adaptive_rebalance disabled"}

        min_trades = getattr(self.settings, "min_trades_for_rebalance", 15)
        disable_threshold = getattr(self.settings, "disable_winrate_threshold", 0.30)

        actions = {
            "boosted": [],
            "reduced": [],
            "disabled": [],
            "unchanged": [],
        }

        # Store original allocations for comparison
        original_allocations: dict[str, float] = {}

        for name, strategy in self._strategies.items():
            alloc = self._allocations[name]
            stats = strategy.stats
            original_allocations[name] = alloc.max_exposure_pct

            # Skip strategies with insufficient trades
            if stats.trades_total < min_trades:
                actions["unchanged"].append(f"{name} (only {stats.trades_total} trades)")
                continue

            win_rate = stats.win_rate
            actual_trades = stats.wins + stats.losses  # Only count decided trades

            # Don't disable based on win_rate if no actual trades were decided yet
            # (e.g., all trades had profit=0 which doesn't count as win or loss)
            if actual_trades == 0:
                actions["unchanged"].append(f"{name} (no decided trades yet)")
                continue

            # Disable very poor performers
            if win_rate < disable_threshold and alloc.enabled:
                alloc.enabled = False
                await self.stop_strategy(name)
                actions["disabled"].append(f"{name} ({win_rate:.0%} win rate)")
                logger.warning(
                    "Strategy disabled due to low win rate",
                    strategy=name,
                    win_rate=f"{win_rate:.0%}",
                    trades=stats.trades_total,
                )
                continue

            # Adjust exposure based on win rate
            if win_rate >= 0.60:
                # High performer: boost exposure by 40%
                new_exposure = min(alloc.max_exposure_pct * 1.40, 0.35)  # Cap at 35%
                if new_exposure > alloc.max_exposure_pct:
                    alloc.max_exposure_pct = new_exposure
                    actions["boosted"].append(f"{name} ({win_rate:.0%} WR -> {new_exposure:.0%})")

            elif win_rate < 0.45 and win_rate >= disable_threshold:
                # Low performer: reduce exposure by 40%
                new_exposure = max(alloc.max_exposure_pct * 0.60, 0.05)  # Min 5%
                if new_exposure < alloc.max_exposure_pct:
                    alloc.max_exposure_pct = new_exposure
                    actions["reduced"].append(f"{name} ({win_rate:.0%} WR -> {new_exposure:.0%})")

            else:
                # Average performer: keep current
                actions["unchanged"].append(f"{name} ({win_rate:.0%} WR)")

        # Log summary
        if actions["boosted"] or actions["reduced"] or actions["disabled"]:
            logger.info(
                "Strategy rebalancing complete",
                boosted=len(actions["boosted"]),
                reduced=len(actions["reduced"]),
                disabled=len(actions["disabled"]),
            )

        return actions

    def get_allocation(self, name: str) -> StrategyAllocation | None:
        """Get allocation for a strategy."""
        return self._allocations.get(name)
