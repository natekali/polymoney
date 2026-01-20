"""Resolution Farming Strategy.

Buy large volumes in nearly-resolved markets at 97-99¢ for high win-rate
tiny profits scaled through volume.

Features:
- Scan for markets near resolution (>95% probability)
- Calculate expected value based on implied probability
- Scale position based on confidence and liquidity
- High volume, low profit per trade approach
"""

from __future__ import annotations

import time
from dataclasses import dataclass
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
class ResolutionOpportunity:
    """A near-resolution market opportunity."""

    market_id: str
    condition_id: str
    question: str
    token_id: str
    outcome: str
    price: float
    implied_prob: float
    expected_return: float  # Per $1 invested
    time_to_resolution: timedelta
    liquidity: float
    confidence_boost: float  # Extra confidence from news/data


class ResolutionFarmingStrategy(BaseStrategy):
    """Resolution farming strategy.

    Targets markets where one outcome is highly likely (>95%)
    and buys at 97-99¢ for small guaranteed profits.
    """

    name = "resolution_farming"
    description = "Buy near-resolution markets at 97-99¢ for volume-scaled profits"

    def __init__(self, settings: Settings, config: StrategyConfig | None = None) -> None:
        super().__init__(settings, config)
        self._session: aiohttp.ClientSession | None = None
        self._clob_client: Any = None

        # Strategy parameters
        self.min_price = self.config.params.get("min_price", 0.95)  # Only buy >95¢
        self.max_price = self.config.params.get("max_price", 0.99)  # Don't overpay
        self.min_expected_return = self.config.params.get(
            "min_expected_return", 0.005
        )  # 0.5% min
        self.position_size = self.config.params.get("position_size", 50.0)  # $50 per trade
        self.max_time_to_resolution = self.config.params.get(
            "max_time_to_resolution", 24
        )  # hours
        self.min_liquidity = self.config.params.get("min_liquidity", 5000)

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

        logger.info(
            "Resolution farming initialized",
            min_price=f"{self.min_price:.0%}",
            max_price=f"{self.max_price:.0%}",
            position_size=f"${self.position_size:.2f}",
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

    async def scan(self) -> list[dict[str, Any]]:
        """Scan for near-resolution opportunities."""
        if not self._session:
            return []

        opportunities = []

        try:
            markets = await self._fetch_near_resolution_markets()

            for market in markets:
                opp = self._analyze_resolution_opportunity(market)
                if opp:
                    opportunities.append(vars(opp))

            # Sort by expected return
            opportunities.sort(key=lambda x: x["expected_return"], reverse=True)

        except Exception as e:
            logger.error(f"Resolution scan error: {e}")

        return opportunities[:20]

    async def execute(self, opportunity: dict[str, Any]) -> StrategyResult:
        """Execute resolution farming trade."""
        start_time = time.perf_counter()

        try:
            price = opportunity["price"]
            size_usd = min(self.position_size, self.config.max_position_usd)
            shares = size_usd / price

            if self.settings.simulate:
                result = await self._simulate_trade(opportunity, shares)
            else:
                result = await self._execute_trade(opportunity, shares)

            result.execution_time_ms = (time.perf_counter() - start_time) * 1000
            return result

        except Exception as e:
            logger.exception("Resolution farming error")
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="error",
                error=str(e),
            )

    async def _fetch_near_resolution_markets(self) -> list[dict[str, Any]]:
        """Fetch markets near resolution."""
        assert self._session is not None

        try:
            params = {
                "active": "true",
                "closed": "false",
                "limit": 100,
            }

            async with self._session.get(f"{GAMMA_API_URL}/markets", params=params) as resp:
                if resp.status == 200:
                    markets = await resp.json()
                    now = datetime.now(timezone.utc)
                    near_resolution = []

                    for m in markets:
                        # Check if near resolution time
                        end_str = m.get("endDate", "")
                        if not end_str:
                            continue

                        try:
                            end_time = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
                            time_left = end_time - now
                            hours_left = time_left.total_seconds() / 3600

                            if 0 < hours_left <= self.max_time_to_resolution:
                                # Check if one outcome is highly likely
                                yes_price = self.parse_price(m, "Yes")
                                no_price = self.parse_price(m, "No")

                                # Check if any outcome is >95%
                                if (
                                    yes_price >= self.min_price or no_price >= self.min_price
                                ) and float(m.get("liquidityNum", 0)) >= self.min_liquidity:
                                    m["_time_to_resolution"] = time_left
                                    near_resolution.append(m)

                        except (ValueError, TypeError):
                            continue

                    return near_resolution

        except Exception as e:
            logger.debug(f"Failed to fetch markets: {e}")

        return []

    def _analyze_resolution_opportunity(
        self, market: dict[str, Any]
    ) -> ResolutionOpportunity | None:
        """Analyze a near-resolution market."""
        try:
            yes_price = self.parse_price(market, "Yes")
            no_price = self.parse_price(market, "No")

            # Choose the higher probability outcome
            if yes_price >= no_price and yes_price >= self.min_price:
                outcome = "Yes"
                price = yes_price
            elif no_price >= self.min_price:
                outcome = "No"
                price = no_price
            else:
                return None

            # Don't overpay
            if price > self.max_price:
                return None

            # Calculate expected return
            # Win: get $1 for price spent
            # Lose: lose price
            implied_prob = price  # Market-implied probability
            expected_return = (1.0 - price) * implied_prob - price * (1 - implied_prob)

            # Only trade if positive expected return above threshold
            if expected_return < self.min_expected_return:
                return None

            token_id = self.get_token_id(market, outcome)
            if not token_id:
                return None

            return ResolutionOpportunity(
                market_id=market.get("id", ""),
                condition_id=market.get("conditionId", ""),
                question=market.get("question", ""),
                token_id=token_id,
                outcome=outcome,
                price=price,
                implied_prob=implied_prob,
                expected_return=expected_return,
                time_to_resolution=market.get("_time_to_resolution", timedelta(hours=24)),
                liquidity=float(market.get("liquidityNum", 0)),
                confidence_boost=0.0,
            )

        except Exception as e:
            logger.debug(f"Analysis error: {e}")

        return None

    async def _simulate_trade(
        self, opportunity: dict[str, Any], shares: float
    ) -> StrategyResult:
        """Simulate resolution farming trade."""
        import random

        price = opportunity["price"]
        expected_return = opportunity["expected_return"]
        cost = shares * price

        # Simulate outcome based on implied probability
        # With some variance around the market price
        true_prob = opportunity["implied_prob"] + random.uniform(-0.02, 0.02)
        won = random.random() < true_prob

        if won:
            profit = shares * (1.0 - price)  # Get $1 per share, paid price
        else:
            profit = -cost  # Lose entire investment

        # Record position
        position_id = f"res-{opportunity['market_id'][:8]}-{int(time.time())}"
        self._positions[position_id] = {
            "market_id": opportunity["market_id"],
            "outcome": opportunity["outcome"],
            "price": price,
            "shares": shares,
            "cost": cost,
            "won": won,
            "profit": profit,
            "closed": True,
        }

        logger.info(
            "SIMULATED resolution trade",
            market=opportunity["question"][:40],
            outcome=opportunity["outcome"],
            price=f"${price:.3f}",
            shares=f"{shares:.1f}",
            won=won,
            profit=f"${profit:.2f}",
        )

        return StrategyResult(
            success=True,
            strategy_name=self.name,
            action="resolution_buy",
            market_id=opportunity["market_id"],
            outcome=opportunity["outcome"],
            size_usd=cost,
            price=price,
            expected_profit=expected_return * cost,
            actual_profit=profit,
            metadata={
                "implied_prob": opportunity["implied_prob"],
                "time_to_resolution": str(opportunity["time_to_resolution"]),
                "won": won,
            },
        )

    async def _execute_trade(
        self, opportunity: dict[str, Any], shares: float
    ) -> StrategyResult:
        """Execute real resolution farming trade."""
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
                price=opportunity["price"],
                size=shares,
                side=BUY,
                token_id=opportunity["token_id"],
            )

            signed_order = self._clob_client.create_order(order_args)
            response = self._clob_client.post_order(signed_order, OrderType.FOK)

            if response.get("success"):
                order_id = response.get("orderID", "")
                cost = shares * opportunity["price"]

                self._positions[order_id] = {
                    "market_id": opportunity["market_id"],
                    "outcome": opportunity["outcome"],
                    "price": opportunity["price"],
                    "shares": shares,
                    "cost": cost,
                    "closed": False,
                }

                return StrategyResult(
                    success=True,
                    strategy_name=self.name,
                    action="resolution_buy",
                    market_id=opportunity["market_id"],
                    outcome=opportunity["outcome"],
                    size_usd=cost,
                    price=opportunity["price"],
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
