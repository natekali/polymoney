"""Base strategy class for all trading strategies."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from bot.config import Settings

logger = structlog.get_logger()


class StrategyState(str, Enum):
    """Strategy execution state."""

    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    PAUSED = "paused"
    ERROR = "error"


@dataclass
class StrategyConfig:
    """Configuration for a strategy."""

    enabled: bool = True
    max_position_usd: float = 100.0
    min_profit_pct: float = 0.01
    max_daily_trades: int = 100
    scan_interval_ms: int = 2000
    risk_limit_pct: float = 0.1  # Max % of bankroll per strategy

    # Custom params per strategy
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class StrategyResult:
    """Result of a strategy execution."""

    success: bool
    strategy_name: str
    action: str  # buy, sell, hold, arbitrage
    market_id: str = ""
    outcome: str = ""  # Yes, No, Both
    size_usd: float = 0.0
    price: float = 0.0
    expected_profit: float = 0.0
    actual_profit: float = 0.0
    execution_time_ms: float = 0.0
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class StrategyStats:
    """Statistics for strategy performance."""

    name: str
    state: StrategyState = StrategyState.STOPPED
    trades_today: int = 0
    trades_total: int = 0
    wins: int = 0
    losses: int = 0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    exposure_usd: float = 0.0
    best_trade: float = 0.0
    worst_trade: float = 0.0
    avg_trade: float = 0.0
    win_rate: float = 0.0
    last_trade_time: datetime | None = None
    last_scan_time: datetime | None = None
    error_count: int = 0
    last_error: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "name": self.name,
            "state": self.state.value,
            "trades_today": self.trades_today,
            "trades_total": self.trades_total,
            "wins": self.wins,
            "losses": self.losses,
            "realized_pnl": f"${self.realized_pnl:.2f}",
            "unrealized_pnl": f"${self.unrealized_pnl:.2f}",
            "exposure_usd": f"${self.exposure_usd:.2f}",
            "win_rate": f"{self.win_rate:.1%}",
            "best_trade": f"${self.best_trade:.2f}",
            "worst_trade": f"${self.worst_trade:.2f}",
            "avg_trade": f"${self.avg_trade:.2f}",
            "error_count": self.error_count,
        }


class BaseStrategy(ABC):
    """Base class for all trading strategies."""

    name: str = "base"
    description: str = "Base trading strategy"

    def __init__(self, settings: Settings, config: StrategyConfig | None = None) -> None:
        self.settings = settings
        self.config = config or StrategyConfig()
        self._state = StrategyState.STOPPED
        self._stats = StrategyStats(name=self.name)
        self._positions: dict[str, Any] = {}
        self._trade_history: list[StrategyResult] = []
        self._shutdown_event = asyncio.Event()
        self._last_daily_reset = ""

    @staticmethod
    def parse_price(market: dict[str, Any], outcome: str = "Yes") -> float:
        """Parse price from market data, handling various API formats.

        Handles:
        - Dict format: {"Yes": "0.5", "No": "0.5"}
        - String list format: "['0.5', '0.5']"
        - Actual list format: ["0.5", "0.5"] or [0.5, 0.5]
        """
        import json

        try:
            prices = market.get("outcomePrices", {})

            # Handle dict format
            if isinstance(prices, dict):
                return float(prices.get(outcome, 0.5))

            # Handle string that looks like a list
            if isinstance(prices, str):
                try:
                    parsed = json.loads(prices.replace("'", '"'))
                    if isinstance(parsed, list) and len(parsed) > 0:
                        idx = 0 if outcome == "Yes" else 1 if len(parsed) > 1 else 0
                        return float(parsed[idx])
                except (json.JSONDecodeError, ValueError):
                    pass

            # Handle actual list
            if isinstance(prices, list) and len(prices) > 0:
                idx = 0 if outcome == "Yes" else 1 if len(prices) > 1 else 0
                return float(prices[idx])

        except (ValueError, TypeError, IndexError):
            pass

        return 0.5  # Default fallback

    @staticmethod
    def parse_token_ids(market: dict[str, Any]) -> list[str]:
        """Parse token IDs from market data, handling various API formats.

        Handles:
        - Actual list format: ["token1", "token2"]
        - String list format: "['token1', 'token2']" or '["token1", "token2"]'
        - Single string format: "token1"

        Returns:
            List of token ID strings. Empty list if parsing fails.
        """
        import json

        tokens = market.get("clobTokenIds", [])

        # Already a proper list of strings
        if isinstance(tokens, list):
            # Validate each token is a proper string (not single chars like "[")
            valid_tokens = []
            for t in tokens:
                if isinstance(t, str) and len(t) > 1:
                    valid_tokens.append(t)
            if valid_tokens:
                return valid_tokens

        # Handle string that looks like a list
        if isinstance(tokens, str):
            # Check if it's a single token (not starting with [)
            if not tokens.startswith("[") and len(tokens) > 1:
                return [tokens]

            # Try to parse as JSON list
            try:
                parsed = json.loads(tokens.replace("'", '"'))
                if isinstance(parsed, list):
                    return [str(t) for t in parsed if len(str(t)) > 1]
            except (json.JSONDecodeError, ValueError):
                pass

        return []

    @staticmethod
    def get_token_id(market: dict[str, Any], outcome: str = "Yes") -> str:
        """Get a single token ID for a specific outcome.

        Args:
            market: Market data dict
            outcome: "Yes" or "No"

        Returns:
            Token ID string or empty string if not found.
        """
        tokens = BaseStrategy.parse_token_ids(market)
        if not tokens:
            return ""

        if outcome == "Yes":
            return tokens[0]
        elif outcome == "No" and len(tokens) > 1:
            return tokens[1]
        elif outcome == "No" and len(tokens) == 1:
            return tokens[0]  # Some markets might only have one token

        return tokens[0] if tokens else ""

    @property
    def state(self) -> StrategyState:
        """Get current strategy state."""
        return self._state

    @property
    def stats(self) -> StrategyStats:
        """Get strategy statistics."""
        return self._stats

    @property
    def is_running(self) -> bool:
        """Check if strategy is running."""
        return self._state == StrategyState.RUNNING

    async def start(self) -> None:
        """Start the strategy."""
        if self._state == StrategyState.RUNNING:
            logger.warning(f"Strategy {self.name} already running")
            return

        logger.info(f"Starting strategy: {self.name}")
        self._state = StrategyState.STARTING

        try:
            await self.initialize()
            self._state = StrategyState.RUNNING
            self._stats.state = StrategyState.RUNNING
            logger.info(f"Strategy {self.name} started")
        except Exception as e:
            self._state = StrategyState.ERROR
            self._stats.last_error = str(e)
            self._stats.error_count += 1
            logger.exception(f"Failed to start strategy {self.name}")
            raise

    async def stop(self) -> None:
        """Stop the strategy."""
        logger.info(f"Stopping strategy: {self.name}")
        self._shutdown_event.set()
        self._state = StrategyState.STOPPED
        self._stats.state = StrategyState.STOPPED

        try:
            await self.cleanup()
        except Exception as e:
            logger.warning(f"Error during {self.name} cleanup: {e}")

        logger.info(f"Strategy {self.name} stopped")

    def pause(self) -> None:
        """Pause the strategy."""
        if self._state == StrategyState.RUNNING:
            self._state = StrategyState.PAUSED
            self._stats.state = StrategyState.PAUSED
            logger.info(f"Strategy {self.name} paused")

    def resume(self) -> None:
        """Resume the strategy."""
        if self._state == StrategyState.PAUSED:
            self._state = StrategyState.RUNNING
            self._stats.state = StrategyState.RUNNING
            logger.info(f"Strategy {self.name} resumed")

    @abstractmethod
    async def initialize(self) -> None:
        """Initialize strategy resources."""
        pass

    @abstractmethod
    async def cleanup(self) -> None:
        """Clean up strategy resources."""
        pass

    @abstractmethod
    async def scan(self) -> list[dict[str, Any]]:
        """Scan for opportunities. Returns list of opportunities."""
        pass

    @abstractmethod
    async def execute(self, opportunity: dict[str, Any]) -> StrategyResult:
        """Execute a trade based on opportunity."""
        pass

    async def tick(self) -> list[StrategyResult]:
        """Run one iteration of the strategy loop."""
        if self._state != StrategyState.RUNNING:
            return []

        results = []
        self._check_daily_reset()

        try:
            # Check trade limits
            if self._stats.trades_today >= self.config.max_daily_trades:
                return []

            # Scan for opportunities
            opportunities = await self.scan()
            self._stats.last_scan_time = datetime.now(timezone.utc)

            # Execute on best opportunities
            for opp in opportunities[:3]:  # Limit concurrent trades
                if self._stats.trades_today >= self.config.max_daily_trades:
                    break

                result = await self.execute(opp)
                results.append(result)
                self._record_result(result)

        except Exception as e:
            self._stats.error_count += 1
            self._stats.last_error = str(e)
            logger.exception(f"Error in {self.name} tick")

        return results

    def _record_result(self, result: StrategyResult) -> None:
        """Record trade result in statistics."""
        self._trade_history.append(result)

        if result.success:
            # Only count as a trade if it was an actual execution (not just quote placement)
            # A real trade has either: size_usd > 0, or actual_profit != 0, or action is buy/sell
            is_actual_trade = (
                result.size_usd > 0
                or result.actual_profit != 0
                or result.action in ("buy", "sell", "arbitrage", "copy_trade", "dip_buy")
            )

            if is_actual_trade:
                self._stats.trades_today += 1
                self._stats.trades_total += 1
                self._stats.last_trade_time = result.timestamp

                if result.actual_profit > 0:
                    self._stats.wins += 1
                elif result.actual_profit < 0:
                    self._stats.losses += 1

                self._stats.realized_pnl += result.actual_profit

                if result.actual_profit > self._stats.best_trade:
                    self._stats.best_trade = result.actual_profit
                if result.actual_profit < self._stats.worst_trade:
                    self._stats.worst_trade = result.actual_profit

                # Update win rate
                total = self._stats.wins + self._stats.losses
                if total > 0:
                    self._stats.win_rate = self._stats.wins / total

                # Update average
                if self._stats.trades_total > 0:
                    self._stats.avg_trade = self._stats.realized_pnl / self._stats.trades_total

    def _check_daily_reset(self) -> None:
        """Reset daily counters at midnight UTC."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self._last_daily_reset:
            self._stats.trades_today = 0
            self._last_daily_reset = today

    def get_exposure(self) -> float:
        """Get current USD exposure."""
        return sum(
            p.get("size_usd", 0) for p in self._positions.values() if not p.get("closed", False)
        )

    def can_trade(self, size_usd: float) -> bool:
        """Check if we can open a new position."""
        current_exposure = self.get_exposure()
        max_exposure = self.settings.initial_bankroll * self.config.risk_limit_pct
        return (current_exposure + size_usd) <= max_exposure
