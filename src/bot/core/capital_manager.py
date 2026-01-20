"""Autonomous Capital Management System.

Handles:
- Real-time balance fetching from Polymarket
- Dynamic position sizing based on available capital
- Profit compounding and reinvestment
- Smart strategy allocation based on performance
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import aiohttp
import structlog

if TYPE_CHECKING:
    from bot.config import Settings

logger = structlog.get_logger()

# Polymarket API endpoints
CLOB_API_URL = "https://clob.polymarket.com"
GAMMA_API_URL = "https://gamma-api.polymarket.com"


@dataclass
class CapitalState:
    """Current state of capital and performance."""

    balance_usdc: float = 0.0
    available_balance: float = 0.0  # Balance minus open positions
    total_exposure: float = 0.0
    unrealized_pnl: float = 0.0
    realized_pnl: float = 0.0
    peak_balance: float = 0.0
    current_drawdown: float = 0.0
    last_updated: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class StrategyPerformance:
    """Track strategy performance for smart allocation."""

    name: str
    total_trades: int = 0
    winning_trades: int = 0
    total_pnl: float = 0.0
    avg_profit_per_trade: float = 0.0
    win_rate: float = 0.0
    last_trade_time: datetime | None = None
    enabled: bool = True
    allocation_pct: float = 0.0  # Dynamic allocation based on performance


class CapitalManager:
    """Manages capital, position sizing, and strategy allocation autonomously."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._session: aiohttp.ClientSession | None = None
        self._clob_client: Any = None

        # Capital state
        self.state = CapitalState()
        self._initial_balance: float = 0.0

        # Strategy performance tracking
        self._strategy_performance: dict[str, StrategyPerformance] = {}

        # Position sizing parameters
        self._min_position_usd = 2.0  # Minimum $2 per trade
        self._max_single_position_pct = 0.10  # Max 10% per single trade
        self._target_exposure_pct = 0.50  # Target 50% capital deployed

        # Compounding parameters
        self._compound_threshold = 5.0  # Compound after $5 profit
        self._last_compound_check = 0.0

        # Balance fetch interval (5 minutes)
        self._balance_fetch_interval = 300
        self._last_balance_fetch = 0.0

    async def connect(self) -> None:
        """Initialize connections and fetch initial balance."""
        self._session = aiohttp.ClientSession()

        # Initialize CLOB client for live trading
        if not self.settings.simulate:
            try:
                from py_clob_client.client import ClobClient

                private_key = self.settings.polygon_private_key.get_secret_value()

                if self.settings.polymarket_funder_address:
                    self._clob_client = ClobClient(
                        host=CLOB_API_URL,
                        key=private_key,
                        chain_id=137,
                        signature_type=self.settings.clob_signature_type,
                        funder=self.settings.polymarket_funder_address,
                    )
                else:
                    self._clob_client = ClobClient(
                        host=CLOB_API_URL,
                        key=private_key,
                        chain_id=137,
                    )

                self._clob_client.set_api_creds(self._clob_client.derive_api_key())
                logger.info("Capital manager CLOB client connected")

            except Exception as e:
                logger.error("Failed to connect CLOB client", error=str(e))

        # Fetch initial balance
        await self.refresh_balance()

        logger.info(
            "Capital manager initialized",
            balance=f"${self.state.balance_usdc:.2f}",
            mode="LIVE" if not self.settings.simulate else "SIMULATION",
        )

    async def disconnect(self) -> None:
        """Clean up connections."""
        if self._session:
            await self._session.close()
            self._session = None
        self._clob_client = None

    async def refresh_balance(self) -> float:
        """Fetch current balance from Polymarket.

        Returns:
            Current USDC balance
        """
        current_time = time.time()

        # Rate limit balance fetches
        if current_time - self._last_balance_fetch < 60:  # Min 60 seconds between fetches
            return self.state.balance_usdc

        self._last_balance_fetch = current_time

        # In simulation mode, use settings bankroll
        if self.settings.simulate:
            if self._initial_balance == 0:
                self._initial_balance = self.settings.initial_bankroll
                self.state.balance_usdc = self.settings.initial_bankroll
                self.state.peak_balance = self.settings.initial_bankroll
            return self.state.balance_usdc

        # Live mode - fetch from Polymarket
        try:
            balance = await self._fetch_polymarket_balance()

            if balance > 0:
                self.state.balance_usdc = balance
                self.state.last_updated = datetime.now(timezone.utc)

                # Track initial and peak
                if self._initial_balance == 0:
                    self._initial_balance = balance
                if balance > self.state.peak_balance:
                    self.state.peak_balance = balance

                # Calculate drawdown
                if self.state.peak_balance > 0:
                    self.state.current_drawdown = 1 - (balance / self.state.peak_balance)

                logger.info(
                    "Balance updated",
                    balance=f"${balance:.2f}",
                    pnl=f"${balance - self._initial_balance:.2f}",
                    drawdown=f"{self.state.current_drawdown:.1%}",
                )

        except Exception as e:
            logger.error("Failed to fetch balance", error=str(e))

        return self.state.balance_usdc

    async def _fetch_polymarket_balance(self) -> float:
        """Fetch USDC balance from Polymarket CLOB API."""
        if not self._clob_client:
            return 0.0

        try:
            from py_clob_client.clob_types import BalanceAllowanceParams, AssetType

            # Create params for COLLATERAL (USDC) balance
            params = BalanceAllowanceParams(
                asset_type=AssetType.COLLATERAL,
                signature_type=self.settings.clob_signature_type,
            )

            # Get balance from CLOB client
            balance_response = self._clob_client.get_balance_allowance(params)

            if balance_response:
                # Extract USDC balance (in smallest units, divide by 10^6 for USDC)
                balance_raw = float(balance_response.get("balance", 0))
                balance_usdc = balance_raw / 1_000_000  # USDC has 6 decimals
                return balance_usdc

        except Exception as e:
            logger.error("CLOB balance fetch failed", error=str(e))

            # Fallback: try to get from positions/orders
            try:
                return await self._estimate_balance_from_activity()
            except Exception:
                pass

        return 0.0

    async def _estimate_balance_from_activity(self) -> float:
        """Estimate balance from open orders and positions."""
        if not self._session:
            return 0.0

        # This is a fallback - get address from CLOB client
        try:
            if self._clob_client:
                address = self._clob_client.get_address()

                # Query Gamma API for user positions
                url = f"{GAMMA_API_URL}/positions?user={address}"
                async with self._session.get(url) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        # Sum up position values
                        total_value = sum(
                            float(p.get("value", 0))
                            for p in data
                        )
                        return total_value
        except Exception:
            pass

        return 0.0

    def get_available_capital(self) -> float:
        """Get capital available for new positions.

        Returns:
            Available capital after accounting for exposure
        """
        return max(0, self.state.balance_usdc - self.state.total_exposure)

    def calculate_position_size(
        self,
        strategy_name: str,
        confidence: float = 1.0,
        risk_factor: float = 1.0,
    ) -> float:
        """Calculate optimal position size for a trade.

        Uses dynamic sizing based on:
        - Current balance
        - Strategy performance
        - Confidence level
        - Current exposure

        Args:
            strategy_name: Name of strategy requesting position
            confidence: Trade confidence (0-1)
            risk_factor: Additional risk multiplier

        Returns:
            Position size in USD
        """
        available = self.get_available_capital()

        # Base position: % of available capital
        base_pct = self._max_single_position_pct

        # Scale by strategy performance (boost good performers)
        perf = self._strategy_performance.get(strategy_name)
        if perf and perf.total_trades >= 5:
            # Boost allocation for strategies with good win rate
            if perf.win_rate >= 0.6:
                base_pct *= 1.0 + (perf.win_rate - 0.5)  # Up to 1.5x
            elif perf.win_rate < 0.4:
                base_pct *= 0.5  # Cut losers in half

        # Scale by confidence
        base_pct *= confidence

        # Scale by risk factor
        base_pct *= risk_factor

        # Calculate size
        size = available * base_pct

        # Apply limits
        size = max(self._min_position_usd, size)  # Min $2
        size = min(size, available * 0.15)  # Never more than 15% of available
        size = min(size, 50.0)  # Hard cap $50 per trade for safety

        return round(size, 2)

    def update_exposure(self, delta: float) -> None:
        """Update total exposure after opening/closing position.

        Args:
            delta: Change in exposure (positive = opened, negative = closed)
        """
        self.state.total_exposure = max(0, self.state.total_exposure + delta)
        self.state.available_balance = self.state.balance_usdc - self.state.total_exposure

    def record_trade_result(
        self,
        strategy_name: str,
        pnl: float,
        won: bool,
    ) -> None:
        """Record trade result for performance tracking.

        Args:
            strategy_name: Strategy that made the trade
            pnl: Profit/loss from trade
            won: Whether trade was profitable
        """
        # Get or create performance tracker
        if strategy_name not in self._strategy_performance:
            self._strategy_performance[strategy_name] = StrategyPerformance(
                name=strategy_name
            )

        perf = self._strategy_performance[strategy_name]
        perf.total_trades += 1
        if won:
            perf.winning_trades += 1
        perf.total_pnl += pnl
        perf.win_rate = perf.winning_trades / perf.total_trades
        perf.avg_profit_per_trade = perf.total_pnl / perf.total_trades
        perf.last_trade_time = datetime.now(timezone.utc)

        # Update realized P&L
        self.state.realized_pnl += pnl

        # Compound profits (update available balance)
        if pnl > 0:
            self.state.balance_usdc += pnl
            if self.state.balance_usdc > self.state.peak_balance:
                self.state.peak_balance = self.state.balance_usdc

        logger.info(
            "Trade recorded",
            strategy=strategy_name,
            pnl=f"${pnl:.2f}",
            balance=f"${self.state.balance_usdc:.2f}",
            strategy_win_rate=f"{perf.win_rate:.1%}",
        )

    def get_strategy_allocations(self) -> dict[str, float]:
        """Calculate dynamic allocations for each strategy.

        Better performing strategies get larger allocations.

        Returns:
            Dict of strategy_name -> allocation percentage
        """
        allocations = {}

        # Base allocation for all strategies
        strategies = list(self._strategy_performance.keys())
        if not strategies:
            return {}

        base_allocation = 1.0 / len(strategies)

        # Calculate performance scores
        scores = {}
        for name, perf in self._strategy_performance.items():
            if perf.total_trades < 3:
                # New strategies get base allocation
                scores[name] = 1.0
            else:
                # Score based on win rate and profitability
                win_score = perf.win_rate * 2  # 0-2
                profit_score = 1.0 + (perf.avg_profit_per_trade / 10)  # Scale by avg profit
                scores[name] = max(0.1, win_score * profit_score)

        # Normalize scores to allocations
        total_score = sum(scores.values())
        if total_score > 0:
            for name, score in scores.items():
                allocations[name] = score / total_score

        return allocations

    def should_trade(self, strategy_name: str) -> bool:
        """Check if a strategy should trade based on performance.

        Args:
            strategy_name: Strategy to check

        Returns:
            True if strategy should be allowed to trade
        """
        perf = self._strategy_performance.get(strategy_name)

        if not perf:
            return True  # New strategies can trade

        # Disable consistently losing strategies
        if perf.total_trades >= 10 and perf.win_rate < 0.35:
            logger.warning(
                "Strategy disabled due to poor performance",
                strategy=strategy_name,
                win_rate=f"{perf.win_rate:.1%}",
            )
            return False

        # Disable strategies with large losses
        if perf.total_pnl < -20:  # Lost $20+
            logger.warning(
                "Strategy disabled due to losses",
                strategy=strategy_name,
                pnl=f"${perf.total_pnl:.2f}",
            )
            return False

        return True

    def get_stats(self) -> dict[str, Any]:
        """Get capital management statistics."""
        return {
            "balance": f"${self.state.balance_usdc:.2f}",
            "available": f"${self.get_available_capital():.2f}",
            "exposure": f"${self.state.total_exposure:.2f}",
            "realized_pnl": f"${self.state.realized_pnl:.2f}",
            "drawdown": f"{self.state.current_drawdown:.1%}",
            "peak_balance": f"${self.state.peak_balance:.2f}",
            "strategies": {
                name: {
                    "trades": perf.total_trades,
                    "win_rate": f"{perf.win_rate:.1%}",
                    "pnl": f"${perf.total_pnl:.2f}",
                }
                for name, perf in self._strategy_performance.items()
            },
        }

    def sync_realized_profit(self, pnl: float, source: str = "unknown") -> None:
        """Immediately sync realized profit to available capital.

        This ensures profits from closed positions are immediately
        available for new trades (fast capital rotation).

        Args:
            pnl: Profit/loss amount (positive = profit)
            source: Source of the P&L (arbitrage, strategy, etc.)
        """
        if pnl == 0:
            return

        # Update balance immediately
        self.state.balance_usdc += pnl
        self.state.realized_pnl += pnl

        # Update peak
        if self.state.balance_usdc > self.state.peak_balance:
            self.state.peak_balance = self.state.balance_usdc

        # Update drawdown
        if self.state.peak_balance > 0:
            self.state.current_drawdown = 1 - (self.state.balance_usdc / self.state.peak_balance)

        # Update available balance
        self.state.available_balance = self.state.balance_usdc - self.state.total_exposure

        logger.info(
            "Capital synced",
            source=source,
            pnl=f"${pnl:+.2f}",
            new_balance=f"${self.state.balance_usdc:.2f}",
            available=f"${self.state.available_balance:.2f}",
        )

    def set_balance(self, balance: float) -> None:
        """Set the current balance (for syncing with trader).

        Args:
            balance: New balance value
        """
        self.state.balance_usdc = balance
        self.state.available_balance = balance - self.state.total_exposure

        if balance > self.state.peak_balance:
            self.state.peak_balance = balance

        if self.state.peak_balance > 0:
            self.state.current_drawdown = 1 - (balance / self.state.peak_balance)

    def get_balance(self) -> float:
        """Get current balance for syncing."""
        return self.state.balance_usdc

    def check_and_compound(self, capital_scaler: Any = None) -> dict[str, Any]:
        """Check if compounding conditions are met and compound profits.

        Args:
            capital_scaler: Optional CapitalScaler for tier-aware compounding

        Returns:
            Dict with compounding results
        """
        result = {
            "compounded": False,
            "amount": 0.0,
            "new_balance": self.state.balance_usdc,
            "reason": "",
        }

        realized = self.state.realized_pnl

        # Use capital scaler's compounding logic if available
        if capital_scaler:
            should_compound = capital_scaler.should_compound(
                realized, self.state.balance_usdc
            )
        else:
            # Default: compound after $5 profit
            should_compound = realized >= self._compound_threshold

        if not should_compound:
            result["reason"] = f"Below threshold (realized: ${realized:.2f})"
            return result

        # Compound the realized profits
        compound_amount = realized

        # Reset realized P&L (profits are now part of balance)
        self.state.realized_pnl = 0.0

        # Log the compounding event
        logger.info(
            "Profits compounded",
            amount=f"${compound_amount:.2f}",
            new_balance=f"${self.state.balance_usdc:.2f}",
            tier=capital_scaler.get_capital_tier(self.state.balance_usdc) if capital_scaler else "unknown",
        )

        result["compounded"] = True
        result["amount"] = compound_amount
        result["new_balance"] = self.state.balance_usdc
        result["reason"] = "Threshold met"

        return result

    def get_compounding_status(self) -> dict[str, Any]:
        """Get current compounding status for display.

        Returns:
            Dict with compounding info
        """
        return {
            "realized_pnl": f"${self.state.realized_pnl:.2f}",
            "compound_threshold": f"${self._compound_threshold:.2f}",
            "ready_to_compound": self.state.realized_pnl >= self._compound_threshold,
            "balance": f"${self.state.balance_usdc:.2f}",
            "peak": f"${self.state.peak_balance:.2f}",
        }
