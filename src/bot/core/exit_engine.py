"""Intelligent exit decision engine.

Implements Epic 4: Intelligent Position Management
- Story 4.5: Create Exit Engine Core
- Story 4.6: Dynamic Take-Profit Targets
- Story 4.7: Dynamic Stop-Loss Levels
- Story 4.8: Detect Take-Profit Reached
- Story 4.9: Detect Stop-Loss Breached
- Story 4.10: Intelligent Exit Timing
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from bot.config import Settings
    from bot.core.ai_decider import AIDecider

logger = structlog.get_logger()


class ExitDecision(Enum):
    """Possible exit decisions."""

    HOLD = "hold"
    EXIT = "exit"
    ADJUST_TARGETS = "adjust_targets"


class ExitReason(Enum):
    """Reasons for exiting a position."""

    TAKE_PROFIT = "take_profit"
    STOP_LOSS = "stop_loss"
    MOMENTUM_FADE = "momentum_fade"
    CATALYST_EXPIRED = "catalyst_expired"
    MARKET_RESOLVED = "market_resolved"
    MANUAL = "manual"
    TIME_DECAY = "time_decay"
    TRAILING_STOP = "trailing_stop"


@dataclass
class ExitTargets:
    """Dynamic take-profit and stop-loss targets for a position."""

    take_profit: float  # Price target (e.g., 0.75 for 75 cents)
    stop_loss: float  # Stop level (e.g., 0.45 for 45 cents)
    trailing_stop_pct: float = 0.0  # Trailing stop as percentage
    highest_price: float = 0.0  # Highest price seen (for trailing)

    # Reasoning for targets
    tp_reason: str = ""
    sl_reason: str = ""

    def update_highest(self, current_price: float) -> bool:
        """Update highest price for trailing stop.

        Returns:
            True if trailing stop should trigger
        """
        if current_price > self.highest_price:
            self.highest_price = current_price

        if self.trailing_stop_pct > 0 and self.highest_price > 0:
            trailing_level = self.highest_price * (1 - self.trailing_stop_pct)
            if current_price <= trailing_level:
                return True

        return False


@dataclass
class ExitEvaluation:
    """Result of exit evaluation for a position."""

    decision: ExitDecision
    reason: ExitReason | None = None
    reasoning: str = ""
    confidence: float = 0.0
    recommended_price: float | None = None
    adjusted_targets: ExitTargets | None = None
    urgency: str = "normal"  # normal, high, critical

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for logging."""
        return {
            "decision": self.decision.value,
            "reason": self.reason.value if self.reason else None,
            "reasoning": self.reasoning,
            "confidence": self.confidence,
            "recommended_price": self.recommended_price,
            "urgency": self.urgency,
        }


@dataclass
class PositionContext:
    """Context for exit evaluation."""

    market_id: str
    outcome: str  # YES or NO
    entry_price: float
    current_price: float
    shares: float
    size_usd: float
    entry_time: datetime
    targets: ExitTargets

    # Optional context
    ai_confidence: float = 0.0
    original_edge: float = 0.0
    strategy_name: str = ""
    market_question: str = ""

    @property
    def hold_time_seconds(self) -> float:
        """Get position hold time in seconds."""
        return (datetime.now(timezone.utc) - self.entry_time).total_seconds()

    @property
    def hold_time_hours(self) -> float:
        """Get position hold time in hours."""
        return self.hold_time_seconds / 3600

    @property
    def unrealized_pnl(self) -> float:
        """Calculate unrealized P&L."""
        return (self.current_price - self.entry_price) * self.shares

    @property
    def unrealized_pnl_pct(self) -> float:
        """Calculate unrealized P&L as percentage."""
        if self.entry_price == 0:
            return 0.0
        return (self.current_price - self.entry_price) / self.entry_price * 100


class ExitEngine:
    """Intelligent exit decision engine.

    Makes exit decisions based on:
    - Take-profit targets (dynamic, AI-based)
    - Stop-loss levels (dynamic, risk-based)
    - Momentum detection (price stalling)
    - Catalyst expiration (news impact fading)
    - Time decay (holding too long)
    - Trailing stops (lock in profits)
    """

    def __init__(self, settings: Settings) -> None:
        """Initialize ExitEngine.

        Args:
            settings: Bot settings
        """
        self.settings = settings
        self._ai_decider: AIDecider | None = None

        # Configuration
        self.momentum_window_hours = 2.0  # Hours to detect momentum fade
        self.catalyst_expiry_hours = 24.0  # Hours before catalyst considered stale
        self.max_hold_hours = 72.0  # Max time to hold a position
        self.trailing_start_pct = 0.10  # Start trailing after 10% profit

    def set_ai_decider(self, ai_decider: AIDecider) -> None:
        """Set AI decider for AI-augmented exit decisions.

        Args:
            ai_decider: AIDecider instance
        """
        self._ai_decider = ai_decider

    def calculate_initial_targets(
        self,
        entry_price: float,
        ai_confidence: float,
        edge: float,
        risk_tolerance: float = 0.5,
    ) -> ExitTargets:
        """Calculate initial TP/SL targets for a new position.

        Args:
            entry_price: Entry price
            ai_confidence: AI confidence in the trade (0-1)
            edge: Calculated edge (probability difference)
            risk_tolerance: Risk tolerance factor (0-1, higher = wider stops)

        Returns:
            ExitTargets with TP and SL levels
        """
        # Base target distances
        base_tp_distance = 0.10  # 10 cents base
        base_sl_distance = 0.08  # 8 cents base

        # Adjust based on confidence
        # Higher confidence = wider targets (let winners run)
        confidence_multiplier = 0.5 + ai_confidence  # 0.5 to 1.5

        # Adjust based on edge
        # Higher edge = wider targets
        edge_multiplier = 1.0 + edge  # 1.0 to 1.3 typically

        # Adjust based on risk tolerance
        risk_multiplier = 0.7 + (risk_tolerance * 0.6)  # 0.7 to 1.3

        # Calculate TP
        tp_distance = base_tp_distance * confidence_multiplier * edge_multiplier
        take_profit = min(entry_price + tp_distance, 0.98)  # Cap at 98 cents

        # Calculate SL
        # Wider stops for high confidence (give it room)
        sl_distance = base_sl_distance * risk_multiplier
        if ai_confidence > 0.8:
            sl_distance *= 1.25  # 25% wider for high confidence

        stop_loss = max(entry_price - sl_distance, 0.02)  # Floor at 2 cents

        # Trailing stop percentage (starts after profit threshold)
        trailing_pct = 0.15 if ai_confidence > 0.7 else 0.20  # Tighter for confident

        return ExitTargets(
            take_profit=take_profit,
            stop_loss=stop_loss,
            trailing_stop_pct=trailing_pct,
            highest_price=entry_price,
            tp_reason=f"AI confidence {ai_confidence:.0%}, edge {edge:.1%}",
            sl_reason=f"Risk tolerance {risk_tolerance:.0%}, distance {sl_distance:.2f}",
        )

    def evaluate(self, context: PositionContext) -> ExitEvaluation:
        """Evaluate whether to exit a position.

        Args:
            context: Position context with all relevant data

        Returns:
            ExitEvaluation with decision and reasoning
        """
        # Update trailing stop
        context.targets.update_highest(context.current_price)

        # Check conditions in priority order
        evaluations = [
            self._check_take_profit(context),
            self._check_stop_loss(context),
            self._check_trailing_stop(context),
            self._check_momentum_fade(context),
            self._check_time_decay(context),
        ]

        # Return first EXIT decision, or HOLD if none
        for eval_result in evaluations:
            if eval_result.decision == ExitDecision.EXIT:
                logger.info(
                    "Exit decision made",
                    market_id=context.market_id[:30],
                    reason=eval_result.reason.value if eval_result.reason else "unknown",
                    pnl_pct=f"{context.unrealized_pnl_pct:+.1f}%",
                    hold_hours=f"{context.hold_time_hours:.1f}h",
                )
                return eval_result

        # Check if targets should be adjusted
        adjustment = self._check_target_adjustment(context)
        if adjustment:
            return adjustment

        return ExitEvaluation(
            decision=ExitDecision.HOLD,
            reasoning="No exit conditions met",
            confidence=0.5,
        )

    def _check_take_profit(self, context: PositionContext) -> ExitEvaluation:
        """Check if take-profit target is reached."""
        if context.current_price >= context.targets.take_profit:
            return ExitEvaluation(
                decision=ExitDecision.EXIT,
                reason=ExitReason.TAKE_PROFIT,
                reasoning=f"Price {context.current_price:.3f} >= TP {context.targets.take_profit:.3f}",
                confidence=0.9,
                recommended_price=context.current_price,
                urgency="high",
            )

        return ExitEvaluation(decision=ExitDecision.HOLD)

    def _check_stop_loss(self, context: PositionContext) -> ExitEvaluation:
        """Check if stop-loss level is breached."""
        if context.current_price <= context.targets.stop_loss:
            return ExitEvaluation(
                decision=ExitDecision.EXIT,
                reason=ExitReason.STOP_LOSS,
                reasoning=f"Price {context.current_price:.3f} <= SL {context.targets.stop_loss:.3f}",
                confidence=0.95,
                recommended_price=context.current_price,
                urgency="critical",
            )

        return ExitEvaluation(decision=ExitDecision.HOLD)

    def _check_trailing_stop(self, context: PositionContext) -> ExitEvaluation:
        """Check if trailing stop should trigger."""
        targets = context.targets

        if targets.trailing_stop_pct <= 0 or targets.highest_price <= 0:
            return ExitEvaluation(decision=ExitDecision.HOLD)

        # Only activate trailing after minimum profit
        profit_pct = (targets.highest_price - context.entry_price) / context.entry_price
        if profit_pct < self.trailing_start_pct:
            return ExitEvaluation(decision=ExitDecision.HOLD)

        # Calculate trailing level
        trailing_level = targets.highest_price * (1 - targets.trailing_stop_pct)

        if context.current_price <= trailing_level:
            return ExitEvaluation(
                decision=ExitDecision.EXIT,
                reason=ExitReason.TRAILING_STOP,
                reasoning=f"Price {context.current_price:.3f} dropped from high {targets.highest_price:.3f}",
                confidence=0.85,
                recommended_price=context.current_price,
                urgency="high",
            )

        return ExitEvaluation(decision=ExitDecision.HOLD)

    def _check_momentum_fade(self, context: PositionContext) -> ExitEvaluation:
        """Check if price momentum has faded.

        Detects when price has stalled after a move.
        """
        # Skip if position is new
        if context.hold_time_hours < self.momentum_window_hours:
            return ExitEvaluation(decision=ExitDecision.HOLD)

        # Check if price is flat (not moving toward TP)
        price_change_pct = abs(context.unrealized_pnl_pct)

        # If we're profitable but stalling, consider exit
        if context.unrealized_pnl > 0 and price_change_pct < 2.0:
            # Price hasn't moved much in hours
            if context.hold_time_hours > self.momentum_window_hours * 2:
                return ExitEvaluation(
                    decision=ExitDecision.EXIT,
                    reason=ExitReason.MOMENTUM_FADE,
                    reasoning=f"Price stalled at {price_change_pct:.1f}% gain after {context.hold_time_hours:.1f}h",
                    confidence=0.7,
                    recommended_price=context.current_price,
                    urgency="normal",
                )

        return ExitEvaluation(decision=ExitDecision.HOLD)

    def _check_time_decay(self, context: PositionContext) -> ExitEvaluation:
        """Check if position has been held too long."""
        if context.hold_time_hours > self.max_hold_hours:
            urgency = "normal"
            confidence = 0.6

            # Higher urgency if losing
            if context.unrealized_pnl < 0:
                urgency = "high"
                confidence = 0.8

            return ExitEvaluation(
                decision=ExitDecision.EXIT,
                reason=ExitReason.TIME_DECAY,
                reasoning=f"Position held {context.hold_time_hours:.0f}h (max {self.max_hold_hours}h)",
                confidence=confidence,
                recommended_price=context.current_price,
                urgency=urgency,
            )

        return ExitEvaluation(decision=ExitDecision.HOLD)

    def _check_target_adjustment(self, context: PositionContext) -> ExitEvaluation | None:
        """Check if targets should be adjusted.

        Tightens stops as profit grows.
        """
        targets = context.targets
        profit_pct = context.unrealized_pnl_pct / 100

        # If significant profit, tighten stop to lock in gains
        if profit_pct > 0.15:  # > 15% profit
            # Move stop to breakeven + some profit
            new_stop = context.entry_price + (context.current_price - context.entry_price) * 0.5
            if new_stop > targets.stop_loss:
                new_targets = ExitTargets(
                    take_profit=targets.take_profit,
                    stop_loss=new_stop,
                    trailing_stop_pct=targets.trailing_stop_pct,
                    highest_price=targets.highest_price,
                    tp_reason=targets.tp_reason,
                    sl_reason=f"Stop tightened to lock in {profit_pct:.0%} profit",
                )
                return ExitEvaluation(
                    decision=ExitDecision.ADJUST_TARGETS,
                    reasoning=f"Tightening stop from {targets.stop_loss:.3f} to {new_stop:.3f}",
                    adjusted_targets=new_targets,
                )

        return None

    def format_exit_log(
        self,
        context: PositionContext,
        evaluation: ExitEvaluation,
        exit_price: float,
    ) -> dict[str, Any]:
        """Format exit information for logging.

        Args:
            context: Position context
            evaluation: Exit evaluation result
            exit_price: Actual exit price

        Returns:
            Dict with formatted exit data
        """
        pnl = (exit_price - context.entry_price) * context.shares

        return {
            "market_id": context.market_id,
            "outcome": context.outcome,
            "entry_price": context.entry_price,
            "exit_price": exit_price,
            "shares": context.shares,
            "pnl": pnl,
            "pnl_pct": (exit_price - context.entry_price) / context.entry_price * 100,
            "hold_time_hours": context.hold_time_hours,
            "exit_reason": evaluation.reason.value if evaluation.reason else "unknown",
            "exit_reasoning": evaluation.reasoning,
            "ai_confidence": context.ai_confidence,
            "strategy": context.strategy_name,
        }
