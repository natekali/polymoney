"""Position monitoring loop for autonomous position management.

Implements Epic 4: Intelligent Position Management
- Story 4.2: Create Position Monitor Loop (60s cycle)
- Story 4.3: Calculate Unrealized P&L
- Story 4.4: Calculate Realized P&L
- Story 4.11: Track Hold Time and Exit Reasoning
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Coroutine

import structlog

from bot.core.exit_engine import (
    ExitDecision,
    ExitEngine,
    ExitReason,
    ExitTargets,
    PositionContext,
)

if TYPE_CHECKING:
    from bot.config import Settings
    from bot.core.market_matcher import MarketMatcher
    from bot.core.trader import Trader

logger = structlog.get_logger()


@dataclass
class PositionStats:
    """Statistics for a single position."""

    market_id: str
    outcome: str
    entry_price: float
    current_price: float
    shares: float
    size_usd: float
    unrealized_pnl: float
    unrealized_pnl_pct: float
    hold_time_seconds: float
    targets: ExitTargets | None = None


@dataclass
class MonitoringCycleResult:
    """Result of a single monitoring cycle."""

    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    positions_checked: int = 0
    exits_triggered: int = 0
    take_profits: int = 0
    stop_losses: int = 0
    trailing_stops: int = 0
    momentum_fades: int = 0
    time_decays: int = 0
    total_pnl: float = 0.0
    errors: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for logging."""
        return {
            "timestamp": self.timestamp.isoformat(),
            "positions_checked": self.positions_checked,
            "exits_triggered": self.exits_triggered,
            "take_profits": self.take_profits,
            "stop_losses": self.stop_losses,
            "trailing_stops": self.trailing_stops,
            "momentum_fades": self.momentum_fades,
            "time_decays": self.time_decays,
            "total_pnl": round(self.total_pnl, 2),
            "errors": self.errors,
        }


@dataclass
class TradeRecord:
    """Record of a completed trade."""

    market_id: str
    outcome: str
    entry_price: float
    exit_price: float
    shares: float
    size_usd: float
    realized_pnl: float
    realized_pnl_pct: float
    hold_time_seconds: float
    exit_reason: str
    exit_reasoning: str
    entry_time: datetime
    exit_time: datetime
    strategy: str = ""
    ai_confidence: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for persistence."""
        return {
            "market_id": self.market_id,
            "outcome": self.outcome,
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "shares": self.shares,
            "size_usd": self.size_usd,
            "realized_pnl": self.realized_pnl,
            "realized_pnl_pct": self.realized_pnl_pct,
            "hold_time_seconds": self.hold_time_seconds,
            "exit_reason": self.exit_reason,
            "exit_reasoning": self.exit_reasoning,
            "entry_time": self.entry_time.isoformat(),
            "exit_time": self.exit_time.isoformat(),
            "strategy": self.strategy,
            "ai_confidence": self.ai_confidence,
        }


class PositionMonitor:
    """Autonomous position monitoring loop.

    Monitors all open positions and:
    - Fetches current prices every 60 seconds (NFR-PERF-005)
    - Updates unrealized P&L
    - Triggers ExitEngine evaluation
    - Executes exits via Trader
    - Records trade history
    """

    # Monitoring interval in seconds (NFR-PERF-005)
    MONITOR_INTERVAL = 60

    def __init__(self, settings: Settings) -> None:
        """Initialize PositionMonitor.

        Args:
            settings: Bot settings
        """
        self.settings = settings
        self.exit_engine = ExitEngine(settings)
        self._running = False
        self._monitor_task: asyncio.Task | None = None

        # Components (set externally)
        self._trader: Trader | None = None
        self._market_matcher: MarketMatcher | None = None

        # Position targets tracking
        self._position_targets: dict[str, ExitTargets] = {}

        # Trade history
        self._trade_history: list[TradeRecord] = []
        self._cumulative_realized_pnl = 0.0

        # Callbacks
        self._exit_callbacks: list[
            Callable[[TradeRecord], Coroutine[Any, Any, None]]
        ] = []

    def set_trader(self, trader: Trader) -> None:
        """Set the trader component.

        Args:
            trader: Trader instance
        """
        self._trader = trader

    def set_market_matcher(self, market_matcher: MarketMatcher) -> None:
        """Set the market matcher component.

        Args:
            market_matcher: MarketMatcher instance
        """
        self._market_matcher = market_matcher

    def register_exit_callback(
        self,
        callback: Callable[[TradeRecord], Coroutine[Any, Any, None]],
    ) -> None:
        """Register callback for trade exits.

        Args:
            callback: Async function(trade_record)
        """
        self._exit_callbacks.append(callback)

    async def start(self) -> None:
        """Start the monitoring loop."""
        if self._running:
            return

        if not self._trader or not self._market_matcher:
            logger.warning("PositionMonitor started without trader or market_matcher")

        self._running = True
        self._monitor_task = asyncio.create_task(self._monitor_loop())
        logger.info(
            "PositionMonitor started",
            interval_seconds=self.MONITOR_INTERVAL,
        )

    async def stop(self) -> None:
        """Stop the monitoring loop."""
        self._running = False
        if self._monitor_task and not self._monitor_task.done():
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except asyncio.CancelledError:
                pass
        logger.info("PositionMonitor stopped")

    def set_position_targets(
        self,
        market_id: str,
        entry_price: float,
        ai_confidence: float = 0.7,
        edge: float = 0.05,
    ) -> ExitTargets:
        """Set initial exit targets for a new position.

        Args:
            market_id: Market identifier
            entry_price: Entry price
            ai_confidence: AI confidence (0-1)
            edge: Calculated edge

        Returns:
            ExitTargets for the position
        """
        targets = self.exit_engine.calculate_initial_targets(
            entry_price=entry_price,
            ai_confidence=ai_confidence,
            edge=edge,
        )
        self._position_targets[market_id] = targets
        logger.debug(
            "Position targets set",
            market_id=market_id[:30],
            tp=targets.take_profit,
            sl=targets.stop_loss,
        )
        return targets

    def get_position_targets(self, market_id: str) -> ExitTargets | None:
        """Get targets for a position.

        Args:
            market_id: Market identifier

        Returns:
            ExitTargets or None if not set
        """
        return self._position_targets.get(market_id)

    def remove_position_targets(self, market_id: str) -> None:
        """Remove targets for a closed position.

        Args:
            market_id: Market identifier
        """
        if market_id in self._position_targets:
            del self._position_targets[market_id]

    def get_cumulative_pnl(self) -> float:
        """Get cumulative realized P&L.

        Returns:
            Total realized P&L
        """
        return self._cumulative_realized_pnl

    def get_trade_history(self, limit: int = 100) -> list[TradeRecord]:
        """Get recent trade history.

        Args:
            limit: Max records to return

        Returns:
            List of TradeRecords (newest first)
        """
        return self._trade_history[-limit:][::-1]

    def get_stats(self) -> dict[str, Any]:
        """Get monitoring statistics.

        Returns:
            Dict with stats
        """
        total_trades = len(self._trade_history)
        wins = sum(1 for t in self._trade_history if t.realized_pnl > 0)
        losses = sum(1 for t in self._trade_history if t.realized_pnl < 0)

        return {
            "cumulative_pnl": round(self._cumulative_realized_pnl, 2),
            "total_trades": total_trades,
            "wins": wins,
            "losses": losses,
            "win_rate": wins / total_trades if total_trades > 0 else 0.0,
            "positions_tracked": len(self._position_targets),
            "monitoring_active": self._running,
        }

    async def _monitor_loop(self) -> None:
        """Main monitoring loop."""
        while self._running:
            try:
                result = await self._run_monitoring_cycle()

                if result.exits_triggered > 0:
                    logger.info(
                        "Monitoring cycle complete",
                        **result.to_dict(),
                    )

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("Monitoring cycle error", error=str(e))

            await asyncio.sleep(self.MONITOR_INTERVAL)

    async def _run_monitoring_cycle(self) -> MonitoringCycleResult:
        """Run a single monitoring cycle.

        Returns:
            MonitoringCycleResult with summary
        """
        result = MonitoringCycleResult()

        if not self._trader:
            return result

        # Get all positions
        positions = self._trader.get_all_positions()
        if not positions:
            return result

        # Check prices for all positions
        if self._market_matcher:
            position_status = await self._trader.check_position_prices(
                self._market_matcher
            )
        else:
            position_status = {}

        result.positions_checked = len(positions)

        # Evaluate each position
        for market_id, position in positions.items():
            try:
                await self._evaluate_position(
                    market_id,
                    position,
                    position_status.get(market_id, {}),
                    result,
                )
            except Exception as e:
                logger.warning(
                    "Position evaluation error",
                    market_id=market_id[:30],
                    error=str(e),
                )
                result.errors += 1

        return result

    async def _evaluate_position(
        self,
        market_id: str,
        position: Any,
        status: dict[str, Any],
        result: MonitoringCycleResult,
    ) -> None:
        """Evaluate a single position for exit.

        Args:
            market_id: Market identifier
            position: Position object from Trader
            status: Position status from price check
            result: Result object to update
        """
        # Get current price
        current_price = status.get("current_price", position.avg_price)
        if current_price is None or current_price <= 0:
            return

        # Get or create targets
        targets = self._position_targets.get(market_id)
        if not targets:
            targets = self.exit_engine.calculate_initial_targets(
                entry_price=position.avg_price,
                ai_confidence=0.7,  # Default
                edge=0.05,  # Default
            )
            self._position_targets[market_id] = targets

        # Build context
        context = PositionContext(
            market_id=market_id,
            outcome=position.outcome,
            entry_price=position.avg_price,
            current_price=current_price,
            shares=position.shares,
            size_usd=position.size_usd,
            entry_time=position.timestamp,
            targets=targets,
            ai_confidence=getattr(position, "confidence", 0.7),
            strategy_name=getattr(position, "strategy", ""),
        )

        # Evaluate with exit engine
        evaluation = self.exit_engine.evaluate(context)

        # Handle exit decision
        if evaluation.decision == ExitDecision.EXIT:
            await self._execute_exit(context, evaluation, result)

        elif evaluation.decision == ExitDecision.ADJUST_TARGETS:
            # Update targets
            if evaluation.adjusted_targets:
                self._position_targets[market_id] = evaluation.adjusted_targets

    async def _execute_exit(
        self,
        context: PositionContext,
        evaluation: Any,
        result: MonitoringCycleResult,
    ) -> None:
        """Execute an exit and record the trade.

        Args:
            context: Position context
            evaluation: Exit evaluation
            result: Cycle result to update
        """
        if not self._trader:
            return

        # Get position from trader
        position = self._trader.get_position(context.market_id)
        if not position:
            return

        # Execute exit
        exit_result = await self._trader.execute_position_exit(
            context.market_id,
            position,
            context.current_price,
            evaluation.reason.value if evaluation.reason else "unknown",
        )

        if exit_result["success"]:
            # Calculate P&L
            exit_price = exit_result.get("filled_price", context.current_price)
            realized_pnl = (exit_price - context.entry_price) * context.shares

            # Create trade record
            trade_record = TradeRecord(
                market_id=context.market_id,
                outcome=context.outcome,
                entry_price=context.entry_price,
                exit_price=exit_price,
                shares=context.shares,
                size_usd=context.size_usd,
                realized_pnl=realized_pnl,
                realized_pnl_pct=(exit_price - context.entry_price) / context.entry_price * 100,
                hold_time_seconds=context.hold_time_seconds,
                exit_reason=evaluation.reason.value if evaluation.reason else "unknown",
                exit_reasoning=evaluation.reasoning,
                entry_time=context.entry_time,
                exit_time=datetime.now(timezone.utc),
                strategy=context.strategy_name,
                ai_confidence=context.ai_confidence,
            )

            # Update tracking
            self._trade_history.append(trade_record)
            self._cumulative_realized_pnl += realized_pnl
            self.remove_position_targets(context.market_id)

            # Update result
            result.exits_triggered += 1
            result.total_pnl += realized_pnl

            # Categorize exit
            if evaluation.reason == ExitReason.TAKE_PROFIT:
                result.take_profits += 1
            elif evaluation.reason == ExitReason.STOP_LOSS:
                result.stop_losses += 1
            elif evaluation.reason == ExitReason.TRAILING_STOP:
                result.trailing_stops += 1
            elif evaluation.reason == ExitReason.MOMENTUM_FADE:
                result.momentum_fades += 1
            elif evaluation.reason == ExitReason.TIME_DECAY:
                result.time_decays += 1

            # Notify callbacks
            for callback in self._exit_callbacks:
                try:
                    await callback(trade_record)
                except Exception as e:
                    logger.warning("Exit callback failed", error=str(e))

            logger.info(
                "Position exited",
                market_id=context.market_id[:30],
                reason=evaluation.reason.value if evaluation.reason else "unknown",
                pnl=f"${realized_pnl:+.2f}",
                hold_hours=f"{context.hold_time_hours:.1f}h",
            )

        else:
            result.errors += 1
            logger.warning(
                "Exit execution failed",
                market_id=context.market_id[:30],
                error=exit_result.get("error", "unknown"),
            )
