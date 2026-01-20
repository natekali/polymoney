"""Whale Copy Trading Strategy.

Monitor and automatically mirror trades of top-performing traders
for proportional profits.

Features:
- Track top trader wallets and their positions
- Detect new trades in real-time
- Copy trades proportionally based on bankroll
- Filter for high-confidence trades only
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import aiohttp
import structlog

from bot.strategies.base import BaseStrategy, StrategyConfig, StrategyResult

if TYPE_CHECKING:
    from bot.config import Settings

logger = structlog.get_logger()

GAMMA_API_URL = "https://gamma-api.polymarket.com"
CLOB_API_URL = "https://clob.polymarket.com"


@dataclass
class WhaleTrader:
    """A tracked whale trader."""

    address: str
    alias: str
    win_rate: float
    total_pnl: float
    avg_position_size: float
    total_trades: int
    last_trade_time: datetime | None = None
    tracked_since: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class WhaleTrade:
    """A whale trade to potentially copy."""

    whale_address: str
    whale_alias: str
    market_id: str
    condition_id: str
    question: str
    token_id: str
    outcome: str
    side: str  # buy or sell
    price: float
    size_usd: float
    whale_confidence: float  # Based on position size relative to their avg
    timestamp: datetime


class WhaleCopyStrategy(BaseStrategy):
    """Copy top traders' positions.

    Monitors successful traders and mirrors their trades
    with proportional sizing.
    """

    name = "whale_copy"
    description = "Mirror trades from top-performing traders"

    def __init__(self, settings: Settings, config: StrategyConfig | None = None) -> None:
        super().__init__(settings, config)
        self._session: aiohttp.ClientSession | None = None
        self._clob_client: Any = None
        self._tracked_whales: dict[str, WhaleTrader] = {}
        self._whale_positions: dict[str, dict[str, Any]] = {}  # whale -> their positions
        self._copied_trades: list[WhaleTrade] = []

        # Strategy parameters
        self.min_whale_winrate = self.config.params.get("min_whale_winrate", 0.60)  # 60%+
        self.min_whale_pnl = self.config.params.get("min_whale_pnl", 1000)  # $1000+
        self.copy_ratio = self.config.params.get("copy_ratio", 0.1)  # 10% of whale size
        self.max_copy_size = self.config.params.get("max_copy_size", 100.0)  # $100 max
        self.min_position_size = self.config.params.get("min_position_size", 500)  # $500+
        self.cooldown_seconds = self.config.params.get("cooldown_seconds", 60)

        # Top whale addresses (would be dynamically updated in production)
        self._whale_addresses: list[str] = self.config.params.get("whale_addresses", [])

    async def initialize(self) -> None:
        """Initialize connections and load whale data."""
        timeout = aiohttp.ClientTimeout(total=10, connect=5)
        self._session = aiohttp.ClientSession(timeout=timeout)

        self._usdc_balance: float = 0.0
        self._last_balance_check: float = 0.0

        if not self.settings.simulate:
            try:
                from py_clob_client.client import ClobClient

                private_key = self.settings.polygon_private_key.get_secret_value()

                # Configure for embedded wallets (Privy/Google OAuth) if funder is set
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
                self._update_balance()
            except Exception as e:
                logger.error(f"Failed to connect CLOB: {e}")
                raise

        # Load or discover top whales
        await self._discover_whales()

        logger.info(
            "Whale copy strategy initialized",
            tracked_whales=len(self._tracked_whales),
            min_winrate=f"{self.min_whale_winrate:.0%}",
            copy_ratio=f"{self.copy_ratio:.0%}",
        )

    def _update_balance(self) -> float:
        """Update cached USDC balance from CLOB."""
        if not self._clob_client or self.settings.simulate:
            self._usdc_balance = self.settings.initial_bankroll
            return self._usdc_balance

        try:
            from py_clob_client.clob_types import BalanceAllowanceParams, AssetType
            params = BalanceAllowanceParams(asset_type=AssetType.COLLATERAL)
            result = self._clob_client.get_balance_allowance(params)
            balance_raw = int(result.get("balance", "0"))
            clob_balance = balance_raw / 1_000_000

            # CLOB API returns 0 for embedded wallets (Google OAuth)
            # Use configured bankroll if CLOB reports 0
            if clob_balance == 0:
                self._usdc_balance = self.settings.initial_bankroll
                logger.debug(f"Using configured bankroll: ${self._usdc_balance:.2f}")
            else:
                self._usdc_balance = clob_balance
                logger.debug(f"CLOB balance: ${self._usdc_balance:.2f}")

            self._last_balance_check = time.time()
            return self._usdc_balance
        except Exception as e:
            logger.warning(f"Failed to check balance: {e}")
            self._usdc_balance = self.settings.initial_bankroll
            return self._usdc_balance

    def _has_sufficient_balance(self, required_usd: float) -> bool:
        """Check if we have sufficient balance."""
        if time.time() - self._last_balance_check > 60:
            self._update_balance()
        return self._usdc_balance >= required_usd

    async def cleanup(self) -> None:
        """Close connections."""
        if self._session:
            await self._session.close()
            self._session = None

    async def _discover_whales(self) -> None:
        """Discover and track top performing traders."""
        # In production, this would query the leaderboard API
        # For now, use predefined addresses or discover from recent large trades

        if self._whale_addresses:
            for addr in self._whale_addresses[:10]:
                whale = await self._fetch_whale_stats(addr)
                if whale and whale.win_rate >= self.min_whale_winrate:
                    self._tracked_whales[addr] = whale

        # Also discover from recent high-volume traders
        whales = await self._fetch_top_traders()
        for whale in whales:
            if (
                whale.win_rate >= self.min_whale_winrate
                and whale.total_pnl >= self.min_whale_pnl
                and whale.address not in self._tracked_whales
            ):
                self._tracked_whales[whale.address] = whale

        logger.info(f"Tracking {len(self._tracked_whales)} whales")

    async def _fetch_whale_stats(self, address: str) -> WhaleTrader | None:
        """Fetch statistics for a trader."""
        if not self._session:
            return None

        try:
            url = f"{GAMMA_API_URL}/users/{address}/stats"
            async with self._session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    wins = data.get("wins", 0)
                    losses = data.get("losses", 0)
                    total = wins + losses

                    return WhaleTrader(
                        address=address,
                        alias=data.get("alias", address[:8]),
                        win_rate=wins / total if total > 0 else 0,
                        total_pnl=float(data.get("pnl", 0)),
                        avg_position_size=float(data.get("avgPositionSize", 0)),
                        total_trades=total,
                    )
        except Exception as e:
            logger.debug(f"Failed to fetch whale stats for {address}: {e}")

        return None

    async def _fetch_top_traders(self) -> list[WhaleTrader]:
        """Fetch top traders from leaderboard."""
        if not self._session:
            return []

        try:
            # Query leaderboard
            url = f"{GAMMA_API_URL}/leaderboard"
            params = {"limit": 50, "period": "weekly"}

            async with self._session.get(url, params=params) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    whales = []

                    for trader in data.get("traders", []):
                        wins = trader.get("wins", 0)
                        losses = trader.get("losses", 0)
                        total = wins + losses

                        whale = WhaleTrader(
                            address=trader.get("address", ""),
                            alias=trader.get("alias", trader.get("address", "")[:8]),
                            win_rate=wins / total if total > 0 else 0,
                            total_pnl=float(trader.get("pnl", 0)),
                            avg_position_size=float(trader.get("avgPositionSize", 1000)),
                            total_trades=total,
                        )
                        whales.append(whale)

                    return whales

        except Exception as e:
            logger.debug(f"Failed to fetch leaderboard: {e}")

        return []

    async def scan(self) -> list[dict[str, Any]]:
        """Scan for new whale trades to copy."""
        if not self._session:
            return []

        opportunities = []

        try:
            for whale_addr, whale in self._tracked_whales.items():
                new_trades = await self._check_whale_trades(whale)

                for trade in new_trades:
                    # Filter for high-confidence trades
                    if trade.whale_confidence >= 0.5:  # Above average position
                        opportunities.append(vars(trade))

            # Sort by confidence
            opportunities.sort(key=lambda x: x["whale_confidence"], reverse=True)

        except Exception as e:
            logger.error(f"Whale scan error: {e}")

        return opportunities[:5]

    async def _check_whale_trades(self, whale: WhaleTrader) -> list[WhaleTrade]:
        """Check for new trades from a whale."""
        if not self._session:
            return []

        new_trades = []

        try:
            url = f"{GAMMA_API_URL}/users/{whale.address}/trades"
            params = {"limit": 10}

            async with self._session.get(url, params=params) as resp:
                if resp.status == 200:
                    trades = await resp.json()

                    for trade in trades:
                        # Check if this is a new trade
                        trade_time = datetime.fromisoformat(
                            trade.get("timestamp", "").replace("Z", "+00:00")
                        )

                        if whale.last_trade_time and trade_time <= whale.last_trade_time:
                            continue

                        # Check cooldown
                        time_since = (datetime.now(timezone.utc) - trade_time).total_seconds()
                        if time_since > self.cooldown_seconds:
                            continue

                        # Check minimum size
                        size_usd = float(trade.get("sizeUsd", 0))
                        if size_usd < self.min_position_size:
                            continue

                        # Calculate confidence based on size vs average
                        confidence = min(size_usd / whale.avg_position_size, 2.0) / 2.0

                        new_trades.append(
                            WhaleTrade(
                                whale_address=whale.address,
                                whale_alias=whale.alias,
                                market_id=trade.get("marketId", ""),
                                condition_id=trade.get("conditionId", ""),
                                question=trade.get("question", ""),
                                token_id=trade.get("tokenId", ""),
                                outcome=trade.get("outcome", ""),
                                side=trade.get("side", "buy"),
                                price=float(trade.get("price", 0)),
                                size_usd=size_usd,
                                whale_confidence=confidence,
                                timestamp=trade_time,
                            )
                        )

                    # Update last trade time
                    if new_trades:
                        whale.last_trade_time = max(t.timestamp for t in new_trades)

        except Exception as e:
            logger.debug(f"Failed to check whale {whale.alias}: {e}")

        return new_trades

    async def execute(self, opportunity: dict[str, Any]) -> StrategyResult:
        """Copy a whale trade."""
        start_time = time.perf_counter()

        try:
            # Calculate copy size
            whale_size = opportunity["size_usd"]
            copy_size = min(whale_size * self.copy_ratio, self.max_copy_size)
            shares = copy_size / opportunity["price"]

            if self.settings.simulate:
                result = await self._simulate_copy(opportunity, shares, copy_size)
            else:
                result = await self._execute_copy(opportunity, shares, copy_size)

            result.execution_time_ms = (time.perf_counter() - start_time) * 1000
            return result

        except Exception as e:
            logger.exception("Whale copy error")
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="error",
                error=str(e),
            )

    async def _simulate_copy(
        self, opportunity: dict[str, Any], shares: float, copy_size: float
    ) -> StrategyResult:
        """Simulate copying a whale trade."""
        import random

        whale_alias = opportunity["whale_alias"]
        whale_confidence = opportunity["whale_confidence"]

        # Simulate based on whale's historical win rate
        whale = self._tracked_whales.get(opportunity["whale_address"])
        win_prob = whale.win_rate if whale else 0.55

        # Adjust for confidence
        win_prob = win_prob + (whale_confidence - 0.5) * 0.1

        won = random.random() < win_prob

        if won:
            # Simulate winning trade - sell at higher price
            sell_price = min(0.99, opportunity["price"] * 1.1)
            profit = shares * (sell_price - opportunity["price"])
        else:
            # Simulate losing - sell at lower price or market goes wrong
            sell_price = max(0.01, opportunity["price"] * 0.85)
            profit = shares * (sell_price - opportunity["price"])

        # Record
        self._copied_trades.append(
            WhaleTrade(
                whale_address=opportunity["whale_address"],
                whale_alias=whale_alias,
                market_id=opportunity["market_id"],
                condition_id=opportunity["condition_id"],
                question=opportunity["question"],
                token_id=opportunity["token_id"],
                outcome=opportunity["outcome"],
                side=opportunity["side"],
                price=opportunity["price"],
                size_usd=copy_size,
                whale_confidence=whale_confidence,
                timestamp=datetime.now(timezone.utc),
            )
        )

        logger.info(
            f"SIMULATED copy trade from {whale_alias}",
            market=opportunity["question"][:30],
            outcome=opportunity["outcome"],
            copy_size=f"${copy_size:.2f}",
            whale_size=f"${opportunity['size_usd']:.2f}",
            profit=f"${profit:.2f}",
            won=won,
        )

        return StrategyResult(
            success=True,
            strategy_name=self.name,
            action="whale_copy",
            market_id=opportunity["market_id"],
            outcome=opportunity["outcome"],
            size_usd=copy_size,
            price=opportunity["price"],
            actual_profit=profit,
            metadata={
                "whale_alias": whale_alias,
                "whale_confidence": whale_confidence,
                "whale_size": opportunity["size_usd"],
                "won": won,
            },
        )

    async def _execute_copy(
        self, opportunity: dict[str, Any], shares: float, copy_size: float
    ) -> StrategyResult:
        """Execute real copy trade."""
        if not self._clob_client:
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="error",
                error="CLOB client not connected",
            )

        try:
            from py_clob_client.clob_types import OrderArgs, OrderType
            from py_clob_client.order_builder.constants import BUY, SELL

            side = BUY if opportunity["side"] == "buy" else SELL

            order_args = OrderArgs(
                price=opportunity["price"],
                size=shares,
                side=side,
                token_id=opportunity["token_id"],
            )

            signed_order = self._clob_client.create_order(order_args)
            response = self._clob_client.post_order(signed_order, OrderType.FOK)

            if response.get("success"):
                order_id = response.get("orderID", "")

                self._positions[order_id] = {
                    "market_id": opportunity["market_id"],
                    "whale": opportunity["whale_alias"],
                    "outcome": opportunity["outcome"],
                    "side": opportunity["side"],
                    "price": opportunity["price"],
                    "shares": shares,
                    "size_usd": copy_size,
                }

                logger.info(
                    f"Copied trade from {opportunity['whale_alias']}",
                    order_id=order_id,
                    size=f"${copy_size:.2f}",
                )

                return StrategyResult(
                    success=True,
                    strategy_name=self.name,
                    action="whale_copy",
                    market_id=opportunity["market_id"],
                    outcome=opportunity["outcome"],
                    size_usd=copy_size,
                    price=opportunity["price"],
                    metadata={
                        "order_id": order_id,
                        "whale_alias": opportunity["whale_alias"],
                    },
                )
            else:
                return StrategyResult(
                    success=False,
                    strategy_name=self.name,
                    action="copy",
                    error=response.get("errorMsg", "Order failed"),
                )

        except Exception as e:
            return StrategyResult(
                success=False, strategy_name=self.name, action="error", error=str(e)
            )
