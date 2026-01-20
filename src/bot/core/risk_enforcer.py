"""Risk enforcement for autonomous trading.

Implements Epic 6: Capital & Risk Management
- Story 6.3: Enforce Single-Position Limits
- Story 6.4: Enforce Total Exposure Limits
- Story 6.5: Drawdown-Based Pause
- Story 6.8: Per-Market Trade Limits
- Story 6.9: Daily Trade Limits
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, date, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from bot.config import Settings
    from bot.core.capital_manager import CapitalManager
    from bot.core.audit_trail import AuditTrail

logger = structlog.get_logger()


class RiskViolationType(Enum):
    """Types of risk violations."""

    POSITION_SIZE_EXCEEDED = "position_size_exceeded"
    EXPOSURE_LIMIT_EXCEEDED = "exposure_limit_exceeded"
    DRAWDOWN_LIMIT_EXCEEDED = "drawdown_limit_exceeded"
    DAILY_TRADE_LIMIT = "daily_trade_limit"
    MARKET_TRADE_LIMIT = "market_trade_limit"
    MIN_EDGE_NOT_MET = "min_edge_not_met"
    MIN_CONFIDENCE_NOT_MET = "min_confidence_not_met"
    INSUFFICIENT_BALANCE = "insufficient_balance"
    MIN_LIQUIDITY_NOT_MET = "min_liquidity_not_met"
    CONSECUTIVE_LOSSES = "consecutive_losses"
    VOLATILITY_COOLDOWN = "volatility_cooldown"


@dataclass
class RiskCheckResult:
    """Result of a risk check."""

    allowed: bool = True
    violations: list[RiskViolationType] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    adjusted_size: float | None = None  # If size was adjusted down

    def add_violation(self, violation: RiskViolationType, message: str) -> None:
        """Add a violation to the result."""
        self.allowed = False
        self.violations.append(violation)
        self.messages.append(message)


@dataclass
class DailyLimits:
    """Track daily trading limits."""

    date: date = field(default_factory=lambda: date.today())
    trades_count: int = 0
    markets_traded: dict[str, int] = field(default_factory=dict)
    total_volume_usd: float = 0.0
    realized_pnl: float = 0.0
    # Consecutive loss tracking
    consecutive_losses: int = 0
    max_consecutive_losses: int = 0
    last_trade_profitable: bool | None = None
    # Volatility scaling
    volatility_event_time: datetime | None = None
    kelly_reduction_factor: float = 1.0

    def reset_if_new_day(self) -> bool:
        """Reset counters if new trading day.

        Returns:
            True if reset occurred
        """
        today = date.today()
        if self.date != today:
            self.date = today
            self.trades_count = 0
            self.markets_traded = {}
            self.total_volume_usd = 0.0
            self.realized_pnl = 0.0
            # Don't reset consecutive losses on new day - carry over
            return True
        return False

    def record_trade_result(self, profitable: bool) -> bool:
        """Record trade result for consecutive loss tracking.

        Args:
            profitable: True if trade was profitable

        Returns:
            True if consecutive loss limit was exceeded
        """
        if profitable:
            self.consecutive_losses = 0
            self.last_trade_profitable = True
        else:
            self.consecutive_losses += 1
            self.last_trade_profitable = False
            if self.consecutive_losses > self.max_consecutive_losses:
                self.max_consecutive_losses = self.consecutive_losses
        return self.consecutive_losses >= 5  # Default threshold

    def trigger_volatility_event(self) -> None:
        """Trigger volatility reduction mode."""
        self.volatility_event_time = datetime.now(timezone.utc)
        self.kelly_reduction_factor = 0.5  # 50% reduction

    def check_volatility_recovery(self, cooldown_hours: float = 24.0) -> bool:
        """Check if volatility cooldown has passed.

        Args:
            cooldown_hours: Hours to wait before recovery

        Returns:
            True if in volatility cooldown
        """
        if self.volatility_event_time is None:
            return False

        elapsed = (datetime.now(timezone.utc) - self.volatility_event_time).total_seconds() / 3600
        if elapsed >= cooldown_hours:
            # Gradually restore (25% per 6 hours after initial 24h)
            recovery_hours = elapsed - cooldown_hours
            recovery_steps = int(recovery_hours / 6)
            self.kelly_reduction_factor = min(1.0, 0.5 + (recovery_steps * 0.25))
            if self.kelly_reduction_factor >= 1.0:
                self.volatility_event_time = None
                self.kelly_reduction_factor = 1.0
            return False
        return True  # Still in cooldown


class RiskEnforcer:
    """Enforces risk limits for autonomous trading.

    Checks:
    - Position size limits (max % per trade)
    - Total exposure limits (max % deployed)
    - Drawdown pause threshold
    - Daily trade limits
    - Per-market trade limits
    - Minimum edge/confidence requirements
    - Minimum liquidity requirements
    """

    def __init__(self, settings: Settings) -> None:
        """Initialize RiskEnforcer.

        Args:
            settings: Bot settings
        """
        self.settings = settings
        self._daily = DailyLimits()
        self._capital_manager: CapitalManager | None = None
        self._audit_trail: AuditTrail | None = None

        # Cache for open positions
        self._open_positions: dict[str, dict[str, Any]] = {}

    def set_capital_manager(self, capital_manager: CapitalManager) -> None:
        """Set capital manager for balance checks.

        Args:
            capital_manager: CapitalManager instance
        """
        self._capital_manager = capital_manager

    def set_audit_trail(self, audit_trail: AuditTrail) -> None:
        """Set audit trail for logging.

        Args:
            audit_trail: AuditTrail instance
        """
        self._audit_trail = audit_trail

    def update_positions(self, positions: dict[str, dict[str, Any]]) -> None:
        """Update cached positions.

        Args:
            positions: Dict of market_id -> position data
        """
        self._open_positions = positions

    async def check_trade(
        self,
        market_id: str,
        size_usd: float,
        current_price: float,
        confidence: float,
        edge: float,
        liquidity_usd: float,
    ) -> RiskCheckResult:
        """Check if a trade is allowed under current risk limits.

        Args:
            market_id: Market identifier
            size_usd: Proposed trade size in USD
            current_price: Current market price
            confidence: AI confidence (0-1)
            edge: Calculated edge
            liquidity_usd: Market liquidity

        Returns:
            RiskCheckResult with allowed status and any violations
        """
        result = RiskCheckResult()
        self._daily.reset_if_new_day()

        # Get current capital state
        balance = self._get_current_balance()
        exposure = self._get_current_exposure()

        # Check minimum confidence
        if confidence < self.settings.min_confidence:
            result.add_violation(
                RiskViolationType.MIN_CONFIDENCE_NOT_MET,
                f"Confidence {confidence:.0%} below minimum {self.settings.min_confidence:.0%}",
            )

        # Check minimum edge
        if edge < self.settings.min_edge_pct:
            result.add_violation(
                RiskViolationType.MIN_EDGE_NOT_MET,
                f"Edge {edge:.1%} below minimum {self.settings.min_edge_pct:.1%}",
            )

        # Check minimum liquidity
        if liquidity_usd < self.settings.min_liquidity_usd:
            result.add_violation(
                RiskViolationType.MIN_LIQUIDITY_NOT_MET,
                f"Liquidity ${liquidity_usd:,.0f} below minimum ${self.settings.min_liquidity_usd:,.0f}",
            )

        # Check sufficient balance
        if size_usd > balance:
            result.add_violation(
                RiskViolationType.INSUFFICIENT_BALANCE,
                f"Trade ${size_usd:.2f} exceeds balance ${balance:.2f}",
            )

        # Check single position limit
        max_position = balance * self.settings.max_position_pct
        if size_usd > max_position:
            result.adjusted_size = max_position
            result.add_violation(
                RiskViolationType.POSITION_SIZE_EXCEEDED,
                f"Position ${size_usd:.2f} exceeds max ${max_position:.2f} ({self.settings.max_position_pct:.0%})",
            )

        # Check total exposure limit
        max_exposure = balance * self.settings.max_exposure_pct
        new_exposure = exposure + size_usd
        if new_exposure > max_exposure:
            result.add_violation(
                RiskViolationType.EXPOSURE_LIMIT_EXCEEDED,
                f"New exposure ${new_exposure:.2f} exceeds max ${max_exposure:.2f} ({self.settings.max_exposure_pct:.0%})",
            )

        # Check daily trade limit
        if self._daily.trades_count >= self.settings.max_daily_trades:
            result.add_violation(
                RiskViolationType.DAILY_TRADE_LIMIT,
                f"Daily trades {self._daily.trades_count} >= max {self.settings.max_daily_trades}",
            )

        # Check per-market limit
        market_trades = self._daily.markets_traded.get(market_id, 0)
        if market_trades >= self.settings.max_trades_per_market:
            result.add_violation(
                RiskViolationType.MARKET_TRADE_LIMIT,
                f"Market trades {market_trades} >= max {self.settings.max_trades_per_market}",
            )

        # Check drawdown pause
        await self._check_drawdown(result)

        # Check consecutive losses
        if self._daily.consecutive_losses >= 5:
            result.add_violation(
                RiskViolationType.CONSECUTIVE_LOSSES,
                f"Consecutive losses {self._daily.consecutive_losses} >= threshold 5",
            )

        # Check volatility cooldown
        if self._daily.check_volatility_recovery():
            result.add_violation(
                RiskViolationType.VOLATILITY_COOLDOWN,
                f"In volatility cooldown (Kelly reduced to {self._daily.kelly_reduction_factor:.0%})",
            )

        # Log violations
        if not result.allowed:
            logger.warning(
                "Trade blocked by risk enforcer",
                market_id=market_id[:30] if market_id else None,
                size_usd=f"${size_usd:.2f}",
                violations=[v.value for v in result.violations],
            )

            if self._audit_trail:
                from bot.core.audit_trail import AuditEventType, AuditSeverity

                await self._audit_trail.log_event(
                    AuditEventType.RISK_LIMIT_HIT,
                    f"Trade blocked: {', '.join(result.messages[:2])}",
                    AuditSeverity.WARNING,
                    {
                        "violations": [v.value for v in result.violations],
                        "size_usd": size_usd,
                        "balance": balance,
                        "exposure": exposure,
                    },
                    market_id=market_id,
                )

        return result

    def record_trade(
        self,
        market_id: str,
        size_usd: float,
        is_entry: bool = True,
    ) -> None:
        """Record a trade for limit tracking.

        Args:
            market_id: Market identifier
            size_usd: Trade size
            is_entry: True if entry, False if exit
        """
        self._daily.reset_if_new_day()

        if is_entry:
            self._daily.trades_count += 1
            self._daily.markets_traded[market_id] = (
                self._daily.markets_traded.get(market_id, 0) + 1
            )
            self._daily.total_volume_usd += size_usd

            logger.debug(
                "Trade recorded",
                daily_trades=self._daily.trades_count,
                market_trades=self._daily.markets_traded.get(market_id, 0),
            )

    def record_pnl(self, pnl: float) -> bool:
        """Record P&L for daily tracking.

        Args:
            pnl: Realized P&L

        Returns:
            True if consecutive loss limit was exceeded
        """
        self._daily.realized_pnl += pnl

        # Track consecutive losses
        profitable = pnl > 0
        exceeded = self._daily.record_trade_result(profitable)

        if exceeded:
            logger.warning(
                "Consecutive loss limit reached",
                consecutive_losses=self._daily.consecutive_losses,
                daily_pnl=f"${self._daily.realized_pnl:.2f}",
            )

        # Check for volatility event (large single loss > 10% of daily volume)
        if pnl < 0 and self._daily.total_volume_usd > 0:
            loss_pct = abs(pnl) / self._daily.total_volume_usd
            if loss_pct > 0.10:  # Single loss > 10% of daily volume
                self.trigger_volatility_event(f"Large loss: ${abs(pnl):.2f} ({loss_pct:.1%} of daily volume)")

        return exceeded

    def trigger_volatility_event(self, reason: str) -> None:
        """Trigger volatility reduction mode.

        Args:
            reason: Why volatility event was triggered
        """
        self._daily.trigger_volatility_event()
        logger.warning(
            "Volatility event triggered - reducing position sizes",
            reason=reason,
            kelly_factor=f"{self._daily.kelly_reduction_factor:.0%}",
        )

    def get_kelly_factor(self) -> float:
        """Get current Kelly reduction factor for position sizing.

        Returns:
            Factor to multiply Kelly fraction by (0.5 to 1.0)
        """
        self._daily.check_volatility_recovery()  # Update recovery if applicable
        return self._daily.kelly_reduction_factor

    def reset_consecutive_losses(self) -> None:
        """Manually reset consecutive loss counter (e.g., after manual review)."""
        self._daily.consecutive_losses = 0
        logger.info("Consecutive loss counter reset")

    def _get_current_balance(self) -> float:
        """Get current available balance."""
        if self._capital_manager:
            return self._capital_manager.state.available_balance
        return self.settings.initial_bankroll

    def _get_current_exposure(self) -> float:
        """Get current total exposure."""
        if self._capital_manager:
            return self._capital_manager.state.total_exposure
        return sum(p.get("size_usd", 0) for p in self._open_positions.values())

    async def _check_drawdown(self, result: RiskCheckResult) -> None:
        """Check if drawdown limit is exceeded.

        Args:
            result: Result to update with violations
        """
        if not self._capital_manager:
            return

        state = self._capital_manager.state
        if state.peak_balance <= 0:
            return

        # Calculate current drawdown
        drawdown = (state.peak_balance - state.balance_usdc) / state.peak_balance

        if drawdown >= self.settings.drawdown_pause_pct:
            result.add_violation(
                RiskViolationType.DRAWDOWN_LIMIT_EXCEEDED,
                f"Drawdown {drawdown:.1%} exceeds limit {self.settings.drawdown_pause_pct:.1%}",
            )

            if self._audit_trail:
                from bot.core.audit_trail import AuditEventType, AuditSeverity

                await self._audit_trail.log_event(
                    AuditEventType.DRAWDOWN_PAUSE,
                    f"Drawdown pause triggered at {drawdown:.1%}",
                    AuditSeverity.WARNING,
                    {
                        "drawdown": drawdown,
                        "limit": self.settings.drawdown_pause_pct,
                        "peak_balance": state.peak_balance,
                        "current_balance": state.balance_usdc,
                    },
                )

    def get_daily_stats(self) -> dict[str, Any]:
        """Get daily trading statistics.

        Returns:
            Dict with daily stats
        """
        self._daily.reset_if_new_day()
        return {
            "date": self._daily.date.isoformat(),
            "trades_count": self._daily.trades_count,
            "max_daily_trades": self.settings.max_daily_trades,
            "trades_remaining": max(0, self.settings.max_daily_trades - self._daily.trades_count),
            "markets_traded": len(self._daily.markets_traded),
            "total_volume_usd": round(self._daily.total_volume_usd, 2),
            "realized_pnl": round(self._daily.realized_pnl, 2),
            "consecutive_losses": self._daily.consecutive_losses,
            "max_consecutive_losses": self._daily.max_consecutive_losses,
            "kelly_reduction_factor": self._daily.kelly_reduction_factor,
            "in_volatility_cooldown": self._daily.volatility_event_time is not None,
        }

    def get_risk_status(self) -> dict[str, Any]:
        """Get current risk status.

        Returns:
            Dict with risk status
        """
        balance = self._get_current_balance()
        exposure = self._get_current_exposure()
        exposure_pct = (exposure / balance * 100) if balance > 0 else 0

        return {
            "balance": round(balance, 2),
            "exposure": round(exposure, 2),
            "exposure_pct": round(exposure_pct, 1),
            "max_exposure_pct": self.settings.max_exposure_pct * 100,
            "max_position_pct": self.settings.max_position_pct * 100,
            "drawdown_pause_pct": self.settings.drawdown_pause_pct * 100,
            "open_positions": len(self._open_positions),
            "daily_stats": self.get_daily_stats(),
        }
