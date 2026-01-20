"""Dip Buying Strategy.

Enter positions when probabilities drop significantly, capitalizing on
misaligned prices with many small transactions.

Features:
- Monitor for significant price drops (panic selling)
- Calculate mean reversion probability
- Scale entries based on dip magnitude
- Penny limit orders on both sides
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
class DipOpportunity:
    """A dip buying opportunity."""

    market_id: str
    condition_id: str
    question: str
    token_id: str
    outcome: str
    current_price: float
    price_1h_ago: float
    price_24h_ago: float
    dip_pct: float  # From recent high
    recovery_probability: float
    liquidity: float
    volume_spike: bool  # High volume = panic


@dataclass
class PriceHistory:
    """Price history for a market."""

    market_id: str
    prices: list[tuple[datetime, float]] = field(default_factory=list)
    high_24h: float = 0.0
    low_24h: float = 1.0


class DipBuyingStrategy(BaseStrategy):
    """Dip buying strategy.

    Buys when prices drop significantly and waits for recovery.
    Also places penny limit orders to catch flash crashes.
    """

    name = "dip_buying"
    description = "Buy significant price dips for mean reversion profits"

    def __init__(self, settings: Settings, config: StrategyConfig | None = None) -> None:
        super().__init__(settings, config)
        self._session: aiohttp.ClientSession | None = None
        self._clob_client: Any = None
        self._price_history: dict[str, PriceHistory] = {}
        self._penny_orders: dict[str, str] = {}  # market_id -> order_id

        # Strategy parameters
        self.min_dip_pct = self.config.params.get("min_dip_pct", 0.15)  # 15% dip
        self.max_entry_price = self.config.params.get("max_entry_price", 0.35)  # Buy under 35¢
        self.position_size = self.config.params.get("position_size", 20.0)
        self.penny_order_price = self.config.params.get("penny_order_price", 0.01)
        self.penny_order_size = self.config.params.get("penny_order_size", 5.0)
        self.take_profit_pct = self.config.params.get("take_profit_pct", 0.20)  # 20% profit
        self.max_markets_tracked = self.config.params.get("max_markets_tracked", 50)

    async def initialize(self) -> None:
        """Initialize connections."""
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

        # Initialize price tracking
        await self._initialize_price_tracking()

        logger.info(
            "Dip buying strategy initialized",
            min_dip=f"{self.min_dip_pct:.0%}",
            max_entry=f"${self.max_entry_price:.2f}",
            penny_price=f"${self.penny_order_price:.2f}",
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
        """Cancel penny orders and close connections."""
        # Cancel all penny orders
        for order_id in self._penny_orders.values():
            await self._cancel_order(order_id)

        if self._session:
            await self._session.close()
            self._session = None

    async def _initialize_price_tracking(self) -> None:
        """Initialize price history for markets."""
        markets = await self._fetch_volatile_markets()

        for market in markets[: self.max_markets_tracked]:
            market_id = market.get("id", "")
            if market_id:
                self._price_history[market_id] = PriceHistory(market_id=market_id)

    async def scan(self) -> list[dict[str, Any]]:
        """Scan for dip buying opportunities."""
        if not self._session:
            return []

        opportunities = []

        try:
            # Update price history
            await self._update_price_history()

            # Find dips
            markets = await self._fetch_markets_with_dips()

            for market in markets:
                opp = self._analyze_dip(market)
                if opp:
                    opportunities.append(vars(opp))

            # Sort by dip magnitude and recovery probability
            opportunities.sort(
                key=lambda x: x["dip_pct"] * x["recovery_probability"], reverse=True
            )

        except Exception as e:
            logger.error(f"Dip scan error: {e}")

        return opportunities[:10]

    async def execute(self, opportunity: dict[str, Any]) -> StrategyResult:
        """Execute dip buy."""
        start_time = time.perf_counter()

        try:
            price = opportunity["current_price"]
            size_usd = self._calculate_position_size(opportunity)
            shares = size_usd / price

            if self.settings.simulate:
                result = await self._simulate_dip_buy(opportunity, shares, size_usd)
            else:
                result = await self._execute_dip_buy(opportunity, shares, size_usd)

            result.execution_time_ms = (time.perf_counter() - start_time) * 1000
            return result

        except Exception as e:
            logger.exception("Dip buy error")
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="error",
                error=str(e),
            )

    def _calculate_position_size(self, opportunity: dict[str, Any]) -> float:
        """Calculate position size based on dip magnitude."""
        base_size = self.position_size

        # Scale up for larger dips
        dip_multiplier = min(opportunity["dip_pct"] / self.min_dip_pct, 2.0)

        # Scale up for high recovery probability
        prob_multiplier = opportunity["recovery_probability"]

        size = base_size * dip_multiplier * prob_multiplier

        return min(size, self.config.max_position_usd)

    async def _fetch_volatile_markets(self) -> list[dict[str, Any]]:
        """Fetch markets with high volatility."""
        assert self._session is not None

        try:
            params = {
                "active": "true",
                "closed": "false",
                "limit": 100,
                "order": "volume24hr",
                "ascending": "false",
            }

            async with self._session.get(f"{GAMMA_API_URL}/markets", params=params) as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception:
            pass

        return []

    async def _fetch_markets_with_dips(self) -> list[dict[str, Any]]:
        """Fetch current prices for tracked markets."""
        assert self._session is not None

        results = []

        try:
            params = {"active": "true", "closed": "false", "limit": 100}

            async with self._session.get(f"{GAMMA_API_URL}/markets", params=params) as resp:
                if resp.status == 200:
                    markets = await resp.json()
                    for m in markets:
                        if m.get("id") in self._price_history:
                            results.append(m)
        except Exception:
            pass

        return results

    async def _update_price_history(self) -> None:
        """Update price history for tracked markets."""
        now = datetime.now(timezone.utc)

        for market_id, history in self._price_history.items():
            if market_id in self._price_history:
                # Fetch current price
                market = await self._fetch_market(market_id)
                if market:
                    yes_price = self.parse_price(market, "Yes")

                    # Add to history
                    history.prices.append((now, yes_price))

                    # Trim old prices (keep 24 hours)
                    cutoff = now - timedelta(hours=24)
                    history.prices = [(t, p) for t, p in history.prices if t > cutoff]

                    # Update 24h high/low
                    if history.prices:
                        prices_only = [p for _, p in history.prices]
                        history.high_24h = max(prices_only)
                        history.low_24h = min(prices_only)

    async def _fetch_market(self, market_id: str) -> dict[str, Any] | None:
        """Fetch single market data."""
        assert self._session is not None

        try:
            async with self._session.get(f"{GAMMA_API_URL}/markets/{market_id}") as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception:
            pass

        return None

    def _analyze_dip(self, market: dict[str, Any]) -> DipOpportunity | None:
        """Analyze a market for dip opportunity."""
        try:
            market_id = market.get("id", "")
            history = self._price_history.get(market_id)

            if not history or not history.prices:
                return None

            # Get current price using robust parser
            current_price = self.parse_price(market, "Yes")

            # Check if we're at a dip from recent high
            if history.high_24h <= 0:
                return None

            dip_pct = (history.high_24h - current_price) / history.high_24h

            # Need minimum dip
            if dip_pct < self.min_dip_pct:
                return None

            # Need price under max entry
            if current_price > self.max_entry_price:
                return None

            # Get historical prices
            now = datetime.now(timezone.utc)
            price_1h_ago = current_price
            price_24h_ago = current_price

            for timestamp, price in history.prices:
                if now - timestamp >= timedelta(hours=1):
                    price_1h_ago = price
                if now - timestamp >= timedelta(hours=24):
                    price_24h_ago = price

            # Calculate recovery probability
            # Higher if: large dip, high volume, not near expiry
            volume = float(market.get("volume24hr", 0))
            liquidity = float(market.get("liquidityNum", 0))

            volume_spike = volume > liquidity * 0.5  # High volume relative to liquidity

            # Simple recovery probability model
            recovery_prob = min(0.3 + dip_pct * 0.5 + (0.1 if volume_spike else 0), 0.8)

            token_id = self.get_token_id(market, "Yes")
            if not token_id:
                return None

            return DipOpportunity(
                market_id=market_id,
                condition_id=market.get("conditionId", ""),
                question=market.get("question", ""),
                token_id=token_id,
                outcome="Yes",
                current_price=current_price,
                price_1h_ago=price_1h_ago,
                price_24h_ago=price_24h_ago,
                dip_pct=dip_pct,
                recovery_probability=recovery_prob,
                liquidity=liquidity,
                volume_spike=volume_spike,
            )

        except Exception as e:
            logger.debug(f"Dip analysis error: {e}")

        return None

    async def _simulate_dip_buy(
        self, opportunity: dict[str, Any], shares: float, size_usd: float
    ) -> StrategyResult:
        """Simulate dip buy."""
        import random

        buy_price = opportunity["current_price"]
        recovery_prob = opportunity["recovery_probability"]

        # Simulate recovery based on probability
        recovered = random.random() < recovery_prob

        if recovered:
            # Price recovers - sell at profit
            recovery_amount = random.uniform(0.5, 1.0) * opportunity["dip_pct"]
            sell_price = buy_price * (1 + recovery_amount)
            profit = shares * (sell_price - buy_price)
        else:
            # Price continues down or stays
            sell_price = buy_price * random.uniform(0.7, 1.1)
            profit = shares * (sell_price - buy_price)

        # Record position
        position_id = f"dip-{opportunity['market_id'][:8]}-{int(time.time())}"
        self._positions[position_id] = {
            "market_id": opportunity["market_id"],
            "outcome": opportunity["outcome"],
            "buy_price": buy_price,
            "shares": shares,
            "size_usd": size_usd,
            "dip_pct": opportunity["dip_pct"],
            "recovered": recovered,
            "profit": profit,
            "closed": True,
        }

        logger.info(
            "SIMULATED dip buy",
            market=opportunity["question"][:30],
            dip=f"{opportunity['dip_pct']:.0%}",
            buy_price=f"${buy_price:.3f}",
            recovered=recovered,
            profit=f"${profit:.2f}",
        )

        return StrategyResult(
            success=True,
            strategy_name=self.name,
            action="dip_buy",
            market_id=opportunity["market_id"],
            outcome=opportunity["outcome"],
            size_usd=size_usd,
            price=buy_price,
            actual_profit=profit,
            metadata={
                "dip_pct": opportunity["dip_pct"],
                "recovery_probability": recovery_prob,
                "recovered": recovered,
                "volume_spike": opportunity["volume_spike"],
            },
        )

    async def _execute_dip_buy(
        self, opportunity: dict[str, Any], shares: float, size_usd: float
    ) -> StrategyResult:
        """Execute real dip buy."""
        if not self._clob_client:
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="error",
                error="CLOB client not connected",
            )

        try:
            from py_clob_client.clob_types import OrderArgs, OrderType
            from py_clob_client.order_builder.constants import BUY

            order_args = OrderArgs(
                price=opportunity["current_price"],
                size=shares,
                side=BUY,
                token_id=opportunity["token_id"],
            )

            signed_order = self._clob_client.create_order(order_args)
            response = self._clob_client.post_order(signed_order, OrderType.FOK)

            if response.get("success"):
                order_id = response.get("orderID", "")

                self._positions[order_id] = {
                    "market_id": opportunity["market_id"],
                    "outcome": opportunity["outcome"],
                    "buy_price": opportunity["current_price"],
                    "shares": shares,
                    "size_usd": size_usd,
                    "dip_pct": opportunity["dip_pct"],
                }

                return StrategyResult(
                    success=True,
                    strategy_name=self.name,
                    action="dip_buy",
                    market_id=opportunity["market_id"],
                    outcome=opportunity["outcome"],
                    size_usd=size_usd,
                    price=opportunity["current_price"],
                    metadata={"order_id": order_id},
                )
            else:
                return StrategyResult(
                    success=False,
                    strategy_name=self.name,
                    action="buy",
                    error=response.get("errorMsg", "Order failed"),
                )

        except Exception as e:
            return StrategyResult(
                success=False, strategy_name=self.name, action="error", error=str(e)
            )

    async def place_penny_orders(self, markets: list[dict[str, Any]]) -> int:
        """Place penny limit orders on markets to catch flash crashes."""
        placed = 0

        for market in markets[:20]:  # Limit to 20 markets
            market_id = market.get("id", "")
            if market_id in self._penny_orders:
                continue  # Already have order

            token_id = self.get_token_id(market, "Yes")
            if not token_id:
                continue

            if self.settings.simulate:
                self._penny_orders[market_id] = f"PENNY-{market_id[:8]}"
                placed += 1
            elif self._clob_client:
                try:
                    from py_clob_client.clob_types import OrderArgs, OrderType
                    from py_clob_client.order_builder.constants import BUY

                    shares = self.penny_order_size / self.penny_order_price

                    # Place YES at 1¢
                    yes_order = OrderArgs(
                        price=self.penny_order_price,
                        size=shares,
                        side=BUY,
                        token_id=token_id,
                    )

                    signed = self._clob_client.create_order(yes_order)
                    response = self._clob_client.post_order(signed, OrderType.GTC)

                    if response.get("success"):
                        self._penny_orders[market_id] = response.get("orderID", "")
                        placed += 1

                except Exception as e:
                    logger.debug(f"Penny order failed: {e}")

        if placed > 0:
            logger.info(f"Placed {placed} penny orders")

        return placed

    async def _cancel_order(self, order_id: str) -> bool:
        """Cancel an order."""
        if self.settings.simulate:
            return True

        if self._clob_client:
            try:
                response = self._clob_client.cancel(order_id=order_id)
                return response.get("canceled", False)
            except Exception:
                pass

        return False
