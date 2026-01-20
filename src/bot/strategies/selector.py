"""Smart Strategy Selector.

Dynamically scores and selects strategies based on:
- Win rate history
- Capital requirements
- Rate limit status
- Time of day activity
- Recent performance (hot/cold streaks)
- Current exposure
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from bot.config import Settings
    from bot.core.capital_scaler import CapitalScaler
    from bot.strategies.base import StrategyStats
    from bot.strategies.manager import StrategyManager

logger = structlog.get_logger()


@dataclass
class StrategyScore:
    """Score result for a strategy."""

    name: str
    score: float  # 0-100
    enabled: bool = True
    reasons: list[str] = field(default_factory=list)

    # Component scores (for debugging)
    win_rate_score: float = 0.0
    capital_score: float = 0.0
    momentum_score: float = 0.0
    exposure_score: float = 0.0
    rate_limit_score: float = 0.0


class StrategySelector:
    """Dynamically selects and scores strategies.

    Scoring factors (weights):
    - Win rate (30%): Higher win rate = higher score
    - Capital fit (25%): Strategy appropriate for capital tier
    - Momentum (20%): Recent performance streak
    - Exposure (15%): How much capacity remains
    - Rate limits (10%): Are dependencies rate-limited

    Score range: 0-100
    Default threshold: 30 (strategies below this are skipped)
    """

    # Scoring weights (must sum to 1.0)
    WEIGHT_WIN_RATE = 0.30
    WEIGHT_CAPITAL = 0.25
    WEIGHT_MOMENTUM = 0.20
    WEIGHT_EXPOSURE = 0.15
    WEIGHT_RATE_LIMIT = 0.10

    # Strategy characteristics
    STRATEGY_INFO: dict[str, dict[str, Any]] = {
        "resolution_farming": {
            "min_capital": 5.0,
            "needs_news": False,
            "high_frequency": True,
            "description": "Near-resolution markets",
        },
        "spread_farming": {
            "min_capital": 10.0,
            "needs_news": False,
            "high_frequency": True,
            "description": "Bid-ask spread capture",
        },
        "dip_buying": {
            "min_capital": 5.0,
            "needs_news": True,
            "high_frequency": False,
            "description": "Buy price dips",
        },
        "market_making": {
            "min_capital": 50.0,
            "needs_news": False,
            "high_frequency": True,
            "description": "Two-sided quoting",
        },
        "whale_copy": {
            "min_capital": 20.0,
            "needs_news": False,
            "high_frequency": False,
            "description": "Copy large traders",
        },
        "multi_arb": {
            "min_capital": 30.0,
            "needs_news": False,
            "high_frequency": True,
            "description": "Cross-market arbitrage",
        },
    }

    # Minimum trades before win rate is trusted
    MIN_TRADES_FOR_WR = 5

    def __init__(
        self,
        settings: Settings,
        capital_scaler: CapitalScaler | None = None,
    ) -> None:
        self.settings = settings
        self.capital_scaler = capital_scaler

        # Track recent results for momentum calculation
        self._recent_results: dict[str, list[bool]] = {}  # Last 10 results per strategy
        self._max_recent = 10

    def score_strategies(
        self,
        strategy_stats: dict[str, StrategyStats],
        capital: float,
        current_exposure: float,
        news_available: bool = True,
        max_exposure: float | None = None,
    ) -> list[StrategyScore]:
        """Score all strategies and return sorted by score.

        Args:
            strategy_stats: Stats dict from StrategyManager.get_all_strategy_stats()
            capital: Available capital in USD
            current_exposure: Current total exposure in USD
            news_available: Whether news APIs are available (not all rate-limited)
            max_exposure: Max allowed exposure (defaults to settings)

        Returns:
            List of StrategyScore, sorted by score descending
        """
        if max_exposure is None:
            max_exposure = capital * self.settings.max_exposure_pct

        scores: list[StrategyScore] = []

        for name, stats in strategy_stats.items():
            score = self._score_strategy(
                name=name,
                stats=stats,
                capital=capital,
                current_exposure=current_exposure,
                max_exposure=max_exposure,
                news_available=news_available,
            )
            scores.append(score)

        # Sort by score descending
        scores.sort(key=lambda s: s.score, reverse=True)
        return scores

    def _score_strategy(
        self,
        name: str,
        stats: StrategyStats,
        capital: float,
        current_exposure: float,
        max_exposure: float,
        news_available: bool,
    ) -> StrategyScore:
        """Calculate score for a single strategy."""
        reasons: list[str] = []
        info = self.STRATEGY_INFO.get(name, {})

        # 1. Win rate score (0-100)
        wr_score = self._calc_win_rate_score(stats, reasons)

        # 2. Capital fit score (0-100)
        cap_score = self._calc_capital_score(name, capital, info, reasons)

        # 3. Momentum score (0-100)
        mom_score = self._calc_momentum_score(name, stats, reasons)

        # 4. Exposure score (0-100)
        exp_score = self._calc_exposure_score(
            current_exposure, max_exposure, capital, reasons
        )

        # 5. Rate limit / dependency score (0-100)
        rl_score = self._calc_rate_limit_score(name, news_available, info, reasons)

        # Calculate weighted total
        total = (
            wr_score * self.WEIGHT_WIN_RATE
            + cap_score * self.WEIGHT_CAPITAL
            + mom_score * self.WEIGHT_MOMENTUM
            + exp_score * self.WEIGHT_EXPOSURE
            + rl_score * self.WEIGHT_RATE_LIMIT
        )

        # Determine if enabled
        min_capital = info.get("min_capital", 5.0)
        enabled = capital >= min_capital

        if not enabled:
            reasons.append(f"Disabled: need ${min_capital:.0f}, have ${capital:.2f}")
            total = 0

        return StrategyScore(
            name=name,
            score=round(total, 1),
            enabled=enabled,
            reasons=reasons,
            win_rate_score=wr_score,
            capital_score=cap_score,
            momentum_score=mom_score,
            exposure_score=exp_score,
            rate_limit_score=rl_score,
        )

    def _calc_win_rate_score(
        self, stats: StrategyStats, reasons: list[str]
    ) -> float:
        """Calculate win rate component (0-100).

        - < MIN_TRADES: Use neutral score (50)
        - 0-30% WR: 0-30 score
        - 30-50% WR: 30-50 score
        - 50-70% WR: 50-80 score
        - 70%+ WR: 80-100 score
        """
        total_trades = stats.wins + stats.losses

        if total_trades < self.MIN_TRADES_FOR_WR:
            reasons.append(f"WR: {total_trades}/{self.MIN_TRADES_FOR_WR} trades (neutral)")
            return 50.0  # Neutral score - give it a chance

        win_rate = stats.win_rate

        if win_rate < 0.30:
            score = win_rate * 100  # 0-30
            reasons.append(f"WR: {win_rate:.0%} (poor)")
        elif win_rate < 0.50:
            score = 30 + (win_rate - 0.30) * 100  # 30-50
            reasons.append(f"WR: {win_rate:.0%} (below avg)")
        elif win_rate < 0.70:
            score = 50 + (win_rate - 0.50) * 150  # 50-80
            reasons.append(f"WR: {win_rate:.0%} (good)")
        else:
            score = 80 + (win_rate - 0.70) * 66.67  # 80-100
            reasons.append(f"WR: {win_rate:.0%} (excellent)")

        return min(score, 100.0)

    def _calc_capital_score(
        self,
        name: str,
        capital: float,
        info: dict[str, Any],
        reasons: list[str],
    ) -> float:
        """Calculate capital fit component (0-100).

        - Below minimum: 0
        - 1-2x minimum: 50-75
        - 2-5x minimum: 75-90
        - 5x+ minimum: 90-100
        """
        min_capital = info.get("min_capital", 5.0)

        if capital < min_capital:
            reasons.append(f"Capital: ${capital:.2f} < ${min_capital:.0f} min")
            return 0.0

        ratio = capital / min_capital

        if ratio < 2:
            score = 50 + (ratio - 1) * 25  # 50-75
            reasons.append(f"Capital: {ratio:.1f}x min (adequate)")
        elif ratio < 5:
            score = 75 + (ratio - 2) * 5  # 75-90
            reasons.append(f"Capital: {ratio:.1f}x min (good)")
        else:
            score = min(90 + (ratio - 5) * 2, 100)  # 90-100
            reasons.append(f"Capital: {ratio:.1f}x min (excellent)")

        return score

    def _calc_momentum_score(
        self,
        name: str,
        stats: StrategyStats,
        reasons: list[str],
    ) -> float:
        """Calculate momentum/streak component (0-100).

        Based on recent trade results:
        - Hot streak (3+ wins in a row): boost score
        - Cold streak (3+ losses in a row): reduce score
        - Mixed/no data: neutral
        """
        recent = self._recent_results.get(name, [])

        if len(recent) < 3:
            reasons.append("Momentum: insufficient data")
            return 50.0  # Neutral

        # Count recent streaks
        last_3 = recent[-3:]
        wins = sum(last_3)
        losses = 3 - wins

        # Weighted recent performance
        last_5 = recent[-5:] if len(recent) >= 5 else recent
        recent_wr = sum(last_5) / len(last_5) if last_5 else 0.5

        if wins == 3:
            score = 80 + recent_wr * 20  # 80-100 hot streak
            reasons.append(f"Momentum: hot streak ({wins}/3)")
        elif losses == 3:
            score = 20 + recent_wr * 20  # 20-40 cold streak
            reasons.append(f"Momentum: cold streak ({losses}/3 losses)")
        else:
            score = 50 + (recent_wr - 0.5) * 60  # 20-80 based on recent WR
            reasons.append(f"Momentum: {recent_wr:.0%} recent")

        return max(0, min(score, 100))

    def _calc_exposure_score(
        self,
        current_exposure: float,
        max_exposure: float,
        capital: float,
        reasons: list[str],
    ) -> float:
        """Calculate exposure capacity component (0-100).

        - 0-50% used: 100-75 score (plenty of room)
        - 50-80% used: 75-40 score
        - 80-100% used: 40-0 score
        """
        if max_exposure <= 0:
            reasons.append("Exposure: no capacity")
            return 0.0

        usage = current_exposure / max_exposure

        if usage < 0.50:
            score = 100 - usage * 50  # 100-75
            reasons.append(f"Exposure: {usage:.0%} used (plenty)")
        elif usage < 0.80:
            score = 75 - (usage - 0.50) * 116.67  # 75-40
            reasons.append(f"Exposure: {usage:.0%} used (moderate)")
        else:
            score = 40 - (usage - 0.80) * 200  # 40-0
            reasons.append(f"Exposure: {usage:.0%} used (limited)")

        return max(0, score)

    def _calc_rate_limit_score(
        self,
        name: str,
        news_available: bool,
        info: dict[str, Any],
        reasons: list[str],
    ) -> float:
        """Calculate rate limit / dependency score (0-100).

        - Dependencies available: 100
        - News-dependent but news unavailable: 30
        - High-frequency strategy: slight boost
        """
        needs_news = info.get("needs_news", False)
        high_freq = info.get("high_frequency", False)

        if needs_news and not news_available:
            reasons.append("Rate limit: news APIs limited")
            return 30.0

        score = 80.0

        if high_freq:
            score += 10  # Slight boost for active strategies
            reasons.append("Rate limit: high-freq OK")
        else:
            reasons.append("Rate limit: OK")

        return min(score, 100)

    def should_run(
        self,
        strategy_name: str,
        score: float,
        threshold: float = 30.0,
    ) -> bool:
        """Determine if a strategy should run based on its score.

        Args:
            strategy_name: Name of strategy
            score: Current score (0-100)
            threshold: Minimum score to run (default 30)

        Returns:
            True if strategy should run
        """
        return score >= threshold

    def get_priority_order(
        self,
        scores: list[StrategyScore],
        threshold: float = 30.0,
    ) -> list[str]:
        """Get strategies in priority order (highest score first).

        Args:
            scores: List of StrategyScore from score_strategies()
            threshold: Minimum score to include

        Returns:
            List of strategy names in priority order
        """
        return [s.name for s in scores if s.enabled and s.score >= threshold]

    def record_result(self, strategy_name: str, success: bool) -> None:
        """Record a trade result for momentum calculation.

        Args:
            strategy_name: Name of strategy
            success: True if trade was profitable
        """
        if strategy_name not in self._recent_results:
            self._recent_results[strategy_name] = []

        self._recent_results[strategy_name].append(success)

        # Keep only last N results
        if len(self._recent_results[strategy_name]) > self._max_recent:
            self._recent_results[strategy_name] = self._recent_results[strategy_name][
                -self._max_recent :
            ]

    def get_score_summary(self, scores: list[StrategyScore]) -> str:
        """Get a formatted summary of strategy scores.

        Args:
            scores: List of StrategyScore

        Returns:
            Formatted string for display
        """
        lines = ["Strategy Scores:", ""]

        for s in scores:
            status = "ON" if s.enabled and s.score >= 30 else "OFF"
            lines.append(f"  [{status}] {s.name}: {s.score:.0f}/100")
            if s.reasons:
                lines.append(f"       {', '.join(s.reasons[:2])}")

        return "\n".join(lines)

    def get_recommendations(
        self,
        scores: list[StrategyScore],
        capital: float,
    ) -> dict[str, Any]:
        """Get recommendations for strategy allocation.

        Args:
            scores: List of StrategyScore
            capital: Available capital

        Returns:
            Dict with recommendations
        """
        enabled = [s for s in scores if s.enabled and s.score >= 30]
        disabled = [s for s in scores if not s.enabled or s.score < 30]

        # Calculate recommended allocation percentages
        total_score = sum(s.score for s in enabled) if enabled else 1
        allocations = {}

        for s in enabled:
            pct = (s.score / total_score) * 0.7  # Use 70% of capital max
            allocations[s.name] = {
                "pct": round(pct, 2),
                "usd": round(capital * pct, 2),
                "score": s.score,
            }

        return {
            "capital": f"${capital:.2f}",
            "enabled_count": len(enabled),
            "disabled_count": len(disabled),
            "allocations": allocations,
            "top_strategy": enabled[0].name if enabled else None,
            "disabled_strategies": [s.name for s in disabled],
        }
