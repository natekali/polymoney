"""Micro-Spread Farming Strategy.

Buy contracts at low prices (e.g., 5¢) and sell at slightly higher prices (e.g., 6¢)
repeatedly for compounded returns through high-volume tiny trades.

Target: 1-2% per trade, thousands of trades daily.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime, timezone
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
class SpreadOpportunity:
    """A micro-spread trading opportunity."""

    market_id: str
    condition_id: str
    question: str
    token_id: str
    outcome: str  # Yes or No
    bid_price: float  # Best bid
    ask_price: float  # Best ask
    spread: float  # ask - bid
    spread_pct: float
    liquidity: float
    volume_24h: float


class SpreadFarmingStrategy(BaseStrategy):
    """Micro-spread farming strategy.

    Targets liquid markets with tight spreads. Places limit orders to
    buy at bid and sell at ask, capturing the spread repeatedly.
    """

    name = "spread_farming"
    description = "Micro-spread farming: buy low, sell high on tight spreads"

    def __init__(self, settings: Settings, config: StrategyConfig | None = None) -> None:
        super().__init__(settings, config)
        self._session: aiohttp.ClientSession | None = None
        self._clob_client: Any = None
        self._active_orders: dict[str, dict] = {}  # order_id -> order details

        # Strategy parameters
        self.min_spread_pct = self.config.params.get("min_spread_pct", 0.01)  # 1%
        self.max_spread_pct = self.config.params.get("max_spread_pct", 0.05)  # 5%
        self.min_liquidity = self.config.params.get("min_liquidity", 5000)
        self.position_size = self.config.params.get("position_size", 10.0)  # $10 per trade
        self.max_concurrent_orders = self.config.params.get("max_concurrent_orders", 5)

    async def initialize(self) -> None:
        """Initialize HTTP session and CLOB client."""
        timeout = aiohttp.ClientTimeout(total=10, connect=5)
        self._session = aiohttp.ClientSession(timeout=timeout)

        self._usdc_balance: float = 0.0
        self._last_balance_check: float = 0.0
        self._order_error_cooldown: float = 0.0  # Cooldown after order errors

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
                logger.info("Spread farming: CLOB client connected",
                           signature_type=self.settings.clob_signature_type)

                # Check initial balance
                self._update_balance()
            except Exception as e:
                logger.error(f"Failed to connect CLOB client: {e}")
                raise

        logger.info(
            "Spread farming strategy initialized",
            min_spread=f"{self.min_spread_pct:.1%}",
            position_size=f"${self.position_size:.2f}",
        )

    async def cleanup(self) -> None:
        """Cancel all active orders and close session."""
        # Cancel pending orders
        for order_id in list(self._active_orders.keys()):
            await self._cancel_order(order_id)

        if self._session:
            await self._session.close()
            self._session = None

        logger.info("Spread farming strategy cleaned up")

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
        """Check if we have sufficient balance for a trade."""
        if time.time() - self._last_balance_check > 60:
            self._update_balance()
        return self._usdc_balance >= required_usd

    async def scan(self) -> list[dict[str, Any]]:
        """Scan for spread farming opportunities."""
        if not self._session:
            return []

        opportunities = []

        try:
            # Fetch active markets with good liquidity
            markets = await self._fetch_liquid_markets()

            for market in markets:
                opp = await self._analyze_spread(market)
                if opp:
                    opportunities.append(vars(opp))

            # Sort by spread percentage (highest first)
            opportunities.sort(key=lambda x: x["spread_pct"], reverse=True)

            if opportunities:
                logger.debug(
                    "Spread opportunities found",
                    count=len(opportunities),
                    best_spread=f"{opportunities[0]['spread_pct']:.2%}",
                )

        except Exception as e:
            logger.error(f"Spread scan error: {e}")

        return opportunities[:10]  # Return top 10

    async def execute(self, opportunity: dict[str, Any]) -> StrategyResult:
        """Execute spread farming trade."""
        start_time = time.perf_counter()

        try:
            # Check if we already have too many orders
            if len(self._active_orders) >= self.max_concurrent_orders:
                return StrategyResult(
                    success=False,
                    strategy_name=self.name,
                    action="hold",
                    error="Max concurrent orders reached",
                )

            # Calculate position (SAFETY: cap at $10 to limit exposure)
            size_usd = min(self.position_size, self.config.max_position_usd, 10.0)
            buy_price = opportunity["bid_price"] + 0.001  # Slightly above bid
            shares = size_usd / buy_price

            # Check balance before trading (live mode)
            if not self.settings.simulate and not self._has_sufficient_balance(size_usd):
                logger.warning(
                    "Insufficient balance for spread farming",
                    required=f"${size_usd:.2f}",
                    available=f"${self._usdc_balance:.2f}",
                )
                return StrategyResult(
                    success=False,
                    strategy_name=self.name,
                    action="skip",
                    error=f"Insufficient balance: need ${size_usd:.2f}, have ${self._usdc_balance:.2f}",
                )

            if self.settings.simulate:
                result = await self._simulate_trade(opportunity, shares, buy_price)
            else:
                result = await self._execute_real_trade(opportunity, shares, buy_price)

            result.execution_time_ms = (time.perf_counter() - start_time) * 1000
            return result

        except Exception as e:
            logger.error(f"Spread farming execution error: {e}")
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="error",
                error=str(e),
                execution_time_ms=(time.perf_counter() - start_time) * 1000,
            )

    async def _fetch_liquid_markets(self) -> list[dict[str, Any]]:
        """Fetch markets with good liquidity."""
        assert self._session is not None

        try:
            params = {
                "active": "true",
                "closed": "false",
                "limit": 100,
                "order": "liquidity",
                "ascending": "false",
            }

            async with self._session.get(f"{GAMMA_API_URL}/markets", params=params) as resp:
                if resp.status == 200:
                    markets = await resp.json()
                    # Filter by minimum liquidity
                    return [
                        m
                        for m in markets
                        if float(m.get("liquidityNum", 0)) >= self.min_liquidity
                    ]
        except Exception as e:
            logger.debug(f"Failed to fetch markets: {e}")

        return []

    async def _analyze_spread(self, market: dict[str, Any]) -> SpreadOpportunity | None:
        """Analyze market for spread opportunity."""
        try:
            condition_id = market.get("conditionId", "")
            if not condition_id:
                return None

            # Get orderbook from CLOB
            orderbook = await self._get_orderbook(condition_id)
            if not orderbook:
                return None

            # Analyze YES side
            yes_bids = orderbook.get("bids", [])
            yes_asks = orderbook.get("asks", [])

            if yes_bids and yes_asks:
                best_bid = float(yes_bids[0].get("price", 0))
                best_ask = float(yes_asks[0].get("price", 0))

                # SAFETY: Skip extreme prices
                if best_bid < 0.10 or best_ask > 0.90:
                    return None

                if 0 < best_bid < best_ask < 1:
                    spread = best_ask - best_bid
                    spread_pct = spread / best_bid

                    # SAFETY: Need at least 2% spread to cover fees
                    min_safe_spread = max(self.min_spread_pct, 0.02)
                    if min_safe_spread <= spread_pct <= self.max_spread_pct:
                        token_id = self.get_token_id(market, "Yes")
                        if not token_id:
                            return None
                        return SpreadOpportunity(
                            market_id=market.get("id", ""),
                            condition_id=condition_id,
                            question=market.get("question", ""),
                            token_id=token_id,
                            outcome="Yes",
                            bid_price=best_bid,
                            ask_price=best_ask,
                            spread=spread,
                            spread_pct=spread_pct,
                            liquidity=float(market.get("liquidityNum", 0)),
                            volume_24h=float(market.get("volume24hr", 0)),
                        )

        except Exception as e:
            logger.debug(f"Spread analysis error: {e}")

        return None

    async def _get_orderbook(self, condition_id: str) -> dict[str, Any] | None:
        """Get orderbook for a market."""
        assert self._session is not None

        try:
            url = f"{CLOB_API_URL}/book"
            params = {"token_id": condition_id}

            async with self._session.get(url, params=params) as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception:
            pass

        return None

    async def _simulate_trade(
        self, opportunity: dict[str, Any], shares: float, buy_price: float
    ) -> StrategyResult:
        """Simulate a spread trade."""
        import random

        # Simulate buy fill
        buy_filled = random.random() > 0.3  # 70% fill rate

        if not buy_filled:
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="buy",
                market_id=opportunity["market_id"],
                error="Buy order not filled (simulated)",
            )

        # Calculate profit (sell at ask)
        sell_price = opportunity["ask_price"] - 0.001
        gross_profit = shares * (sell_price - buy_price)
        fees = shares * buy_price * 0.002  # ~0.2% fees
        net_profit = gross_profit - fees

        # Record position
        position_id = f"spread-{opportunity['market_id'][:8]}-{int(time.time())}"
        self._positions[position_id] = {
            "market_id": opportunity["market_id"],
            "outcome": opportunity["outcome"],
            "buy_price": buy_price,
            "sell_price": sell_price,
            "shares": shares,
            "size_usd": shares * buy_price,
            "profit": net_profit,
            "timestamp": datetime.now(timezone.utc),
            "closed": True,  # Simulated as instant
        }

        logger.info(
            "SIMULATED spread trade",
            market=opportunity["question"][:40],
            buy=f"${buy_price:.3f}",
            sell=f"${sell_price:.3f}",
            profit=f"${net_profit:.4f}",
        )

        return StrategyResult(
            success=True,
            strategy_name=self.name,
            action="spread_trade",
            market_id=opportunity["market_id"],
            outcome=opportunity["outcome"],
            size_usd=shares * buy_price,
            price=buy_price,
            expected_profit=net_profit,
            actual_profit=net_profit,
            metadata={
                "spread_pct": opportunity["spread_pct"],
                "buy_price": buy_price,
                "sell_price": sell_price,
            },
        )

    async def _execute_real_trade(
        self, opportunity: dict[str, Any], shares: float, buy_price: float
    ) -> StrategyResult:
        """Execute real spread trade."""
        if not self._clob_client:
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="error",
                error="CLOB client not connected",
            )

        # Check if in error cooldown (after failed orders)
        if time.time() < self._order_error_cooldown:
            remaining = int(self._order_error_cooldown - time.time())
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="cooldown",
                error=f"Order cooldown: {remaining}s remaining",
            )

        try:
            from py_clob_client.clob_types import OrderArgs, OrderType
            from py_clob_client.order_builder.constants import BUY
            from py_clob_client.exceptions import PolyApiException

            # Place buy limit order
            order_args = OrderArgs(
                price=buy_price,
                size=shares,
                side=BUY,
                token_id=opportunity["token_id"],
            )

            signed_order = self._clob_client.create_order(order_args)
            response = self._clob_client.post_order(signed_order, OrderType.GTC)

            if response.get("success"):
                order_id = response.get("orderID", "")
                self._active_orders[order_id] = {
                    "opportunity": opportunity,
                    "shares": shares,
                    "buy_price": buy_price,
                    "timestamp": datetime.now(timezone.utc),
                }

                logger.info(
                    "Spread buy order placed",
                    order_id=order_id,
                    price=f"${buy_price:.3f}",
                )

                return StrategyResult(
                    success=True,
                    strategy_name=self.name,
                    action="buy_placed",
                    market_id=opportunity["market_id"],
                    outcome=opportunity["outcome"],
                    size_usd=shares * buy_price,
                    price=buy_price,
                    metadata={"order_id": order_id},
                )
            else:
                return StrategyResult(
                    success=False,
                    strategy_name=self.name,
                    action="buy",
                    error=response.get("errorMsg", "Order failed"),
                )

        except PolyApiException as e:
            error_msg = str(e)
            if "not enough balance" in error_msg.lower() or "allowance" in error_msg.lower():
                logger.warning("CLOB order rejected - check Polymarket allowances are set")
                self._order_error_cooldown = time.time() + 300  # 5 minute cooldown
            else:
                logger.error(f"CLOB API error: {error_msg}")
            return StrategyResult(
                success=False, strategy_name=self.name, action="error", error=error_msg
            )
        except Exception as e:
            logger.error(f"Real spread trade error: {e}")
            return StrategyResult(
                success=False, strategy_name=self.name, action="error", error=str(e)
            )

    async def _cancel_order(self, order_id: str) -> bool:
        """Cancel an active order."""
        if not self._clob_client or self.settings.simulate:
            self._active_orders.pop(order_id, None)
            return True

        try:
            response = self._clob_client.cancel(order_id=order_id)
            if response.get("canceled"):
                self._active_orders.pop(order_id, None)
                return True
        except Exception as e:
            logger.warning(f"Failed to cancel order {order_id}: {e}")

        return False

    async def check_fills(self) -> list[StrategyResult]:
        """Check for filled orders and place sell orders."""
        results = []

        # In a real implementation, we'd check order status
        # and place corresponding sell orders when buys fill

        return results
