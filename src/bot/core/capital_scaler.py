"""Adaptive Capital Scaling System.

Scales position sizes and strategy selection based on available capital.
Enables profitable trading even with small bankrolls ($5-20).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    from bot.config import Settings

logger = structlog.get_logger()


@dataclass
class ScaledPosition:
    """Result of position size calculation."""

    size_usd: float
    size_pct: float
    reason: str
    capped_by: str | None = None


class CapitalScaler:
    """Scales positions based on available capital.

    Tier system:
    - Micro ($5-20): 5-10% positions, conservative strategies only
    - Small ($20-100): 10-15% positions, most strategies enabled
    - Standard ($100+): Full Kelly sizing, all strategies

    Features:
    - Adaptive position sizing
    - Strategy enablement based on capital
    - Compounding decisions
    - Risk-adjusted scaling
    """

    # Capital tiers
    TIER_MICRO = 20.0  # $5-20
    TIER_SMALL = 100.0  # $20-100
    TIER_STANDARD = 100.0  # $100+

    # Position size limits by tier
    MICRO_MAX_PCT = 0.15  # 15% max per trade for micro
    SMALL_MAX_PCT = 0.12  # 12% max per trade for small
    STANDARD_MAX_PCT = 0.10  # 10% max per trade for standard

    # Minimum position sizes
    MIN_POSITION_USD = 1.0  # Absolute minimum
    PREFERRED_MIN_USD = 2.0  # Preferred minimum

    # Strategies suitable for low capital (fast turnover, low min size)
    LOW_CAPITAL_STRATEGIES = {
        "resolution_farming",  # Near-resolution markets, high confidence
        "dip_buying",  # Penny positions on dips
        "spread_farming",  # Quick in/out
    }

    # Strategies that need more capital
    HIGH_CAPITAL_STRATEGIES = {
        "market_making",  # Needs inventory
        "whale_copy",  # Copies larger positions
        "multi_arb",  # Needs margin for hedging
    }

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._compound_threshold = 5.0  # Reinvest after $5 profit

    def get_capital_tier(self, capital: float) -> str:
        """Determine capital tier.

        Args:
            capital: Available capital in USD

        Returns:
            Tier name: 'micro', 'small', or 'standard'
        """
        if capital < self.TIER_MICRO:
            return "micro"
        elif capital < self.TIER_SMALL:
            return "small"
        return "standard"

    def calculate_position_size(
        self,
        capital: float,
        confidence: float,
        strategy_name: str = "unknown",
        strategy_win_rate: float = 0.5,
        urgency: float = 1.0,
        max_override: float | None = None,
    ) -> ScaledPosition:
        """Calculate optimal position size based on capital and conditions.

        Args:
            capital: Available capital in USD
            confidence: Trade confidence (0-1)
            strategy_name: Name of strategy for adjustment
            strategy_win_rate: Strategy's historical win rate
            urgency: Urgency multiplier (higher for fast-resolving markets)
            max_override: Optional maximum size override

        Returns:
            ScaledPosition with size and reasoning
        """
        tier = self.get_capital_tier(capital)

        # Base percentage by tier
        if tier == "micro":
            base_pct = 0.08  # 8% base
            max_pct = self.MICRO_MAX_PCT
        elif tier == "small":
            base_pct = 0.06  # 6% base
            max_pct = self.SMALL_MAX_PCT
        else:
            base_pct = 0.05  # 5% base (more conservative with larger capital)
            max_pct = self.STANDARD_MAX_PCT

        # Scale by confidence (0.5-1.0 range maps to 0.5-1.5x)
        confidence_mult = 0.5 + confidence

        # Boost for high win-rate strategies
        win_rate_mult = 1.0
        if strategy_win_rate > 0.55:
            win_rate_mult = 1.0 + (strategy_win_rate - 0.50) * 0.5  # Up to 1.25x at 100%

        # Boost for urgent opportunities (short-term markets)
        urgency_mult = min(urgency, 1.5)  # Cap at 1.5x

        # Calculate final percentage
        final_pct = base_pct * confidence_mult * win_rate_mult * urgency_mult
        final_pct = min(final_pct, max_pct)

        # Calculate USD amount
        size_usd = capital * final_pct

        # Apply caps
        capped_by = None

        # Minimum check
        if size_usd < self.MIN_POSITION_USD:
            if capital >= self.MIN_POSITION_USD:
                size_usd = self.MIN_POSITION_USD
                capped_by = "minimum"
            else:
                return ScaledPosition(
                    size_usd=0.0,
                    size_pct=0.0,
                    reason=f"Capital too low (${capital:.2f} < $1 minimum)",
                    capped_by="insufficient_capital",
                )

        # Absolute cap for safety
        absolute_max = 50.0  # Never more than $50 per trade
        if size_usd > absolute_max:
            size_usd = absolute_max
            capped_by = "absolute_max"

        # Override cap if provided
        if max_override is not None and size_usd > max_override:
            size_usd = max_override
            capped_by = "max_override"

        # Calculate actual percentage
        actual_pct = size_usd / capital if capital > 0 else 0

        reason = (
            f"Tier={tier}, base={base_pct:.1%}, conf={confidence:.2f}, "
            f"wr={strategy_win_rate:.1%} -> {actual_pct:.1%}"
        )

        return ScaledPosition(
            size_usd=round(size_usd, 2),
            size_pct=actual_pct,
            reason=reason,
            capped_by=capped_by,
        )

    def get_enabled_strategies(self, capital: float) -> list[str]:
        """Get list of strategies that should be enabled for current capital.

        Args:
            capital: Available capital in USD

        Returns:
            List of strategy names that should be enabled
        """
        tier = self.get_capital_tier(capital)

        if tier == "micro":
            # Only low-capital strategies for micro tier
            return list(self.LOW_CAPITAL_STRATEGIES)

        elif tier == "small":
            # Low-capital + some high-capital strategies
            enabled = list(self.LOW_CAPITAL_STRATEGIES)
            # Add market making if we have at least $50
            if capital >= 50:
                enabled.append("market_making")
            return enabled

        else:
            # Standard tier: all strategies
            return list(self.LOW_CAPITAL_STRATEGIES | self.HIGH_CAPITAL_STRATEGIES)

    def should_enable_strategy(self, strategy_name: str, capital: float) -> bool:
        """Check if a specific strategy should be enabled.

        Args:
            strategy_name: Strategy to check
            capital: Available capital

        Returns:
            True if strategy should be enabled
        """
        enabled = self.get_enabled_strategies(capital)
        return strategy_name in enabled

    def get_strategy_allocation(
        self, strategy_name: str, capital: float
    ) -> float:
        """Get recommended allocation percentage for a strategy.

        Args:
            strategy_name: Strategy name
            capital: Available capital

        Returns:
            Recommended allocation as percentage (0-1)
        """
        tier = self.get_capital_tier(capital)

        # Base allocations
        allocations = {
            "resolution_farming": 0.20,  # High priority - fast turnover
            "spread_farming": 0.15,
            "dip_buying": 0.10,
            "market_making": 0.15,
            "multi_arb": 0.10,
            "whale_copy": 0.08,
        }

        base = allocations.get(strategy_name, 0.10)

        # Adjust by tier
        if tier == "micro":
            # Concentrate on fewer strategies
            if strategy_name in self.LOW_CAPITAL_STRATEGIES:
                return min(base * 1.5, 0.30)  # Boost low-capital strategies
            return 0.0  # Disable high-capital strategies

        elif tier == "small":
            if strategy_name in self.LOW_CAPITAL_STRATEGIES:
                return base * 1.2  # Slight boost
            return base * 0.7  # Reduce high-capital strategies

        return base  # Standard allocations for standard tier

    def should_compound(self, realized_profit: float, capital: float) -> bool:
        """Determine if profits should be compounded into capital.

        Args:
            realized_profit: Total realized profit
            capital: Current capital

        Returns:
            True if should compound
        """
        # Always compound if profit exceeds threshold
        if realized_profit >= self._compound_threshold:
            return True

        # For micro tier, compound even small profits
        if capital < self.TIER_MICRO and realized_profit >= 1.0:
            return True

        return False

    def get_min_position_for_strategy(self, strategy_name: str) -> float:
        """Get minimum position size for a strategy.

        Args:
            strategy_name: Strategy name

        Returns:
            Minimum position size in USD
        """
        # Lower minimums for low-capital strategies
        if strategy_name in self.LOW_CAPITAL_STRATEGIES:
            return self.MIN_POSITION_USD

        # Higher minimums for strategies that need more capital
        if strategy_name in self.HIGH_CAPITAL_STRATEGIES:
            return 5.0

        return self.PREFERRED_MIN_USD

    def get_scaling_stats(self, capital: float) -> dict:
        """Get current scaling configuration for display.

        Args:
            capital: Current capital

        Returns:
            Dict with scaling info
        """
        tier = self.get_capital_tier(capital)
        enabled = self.get_enabled_strategies(capital)

        return {
            "capital": f"${capital:.2f}",
            "tier": tier,
            "enabled_strategies": enabled,
            "max_position_pct": {
                "micro": f"{self.MICRO_MAX_PCT:.0%}",
                "small": f"{self.SMALL_MAX_PCT:.0%}",
                "standard": f"{self.STANDARD_MAX_PCT:.0%}",
            }[tier],
            "min_position": f"${self.MIN_POSITION_USD:.2f}",
        }
