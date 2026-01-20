"""Market Making Strategy.

Provide liquidity by placing limit orders on both sides of the orderbook.
Earn from bid-ask spreads while maintaining a balanced position.

Features:
- Two-sided quoting (bid and ask)
- Inventory management
- Dynamic spread adjustment based on volatility
- Rewards from liquidity provision
"""

from __future__ import annotations

import asyncio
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
class Quote:
    """A market making quote."""

    market_id: str
    condition_id: str
    question: str
    token_id: str
    outcome: str
    bid_price: float
    ask_price: float
    bid_size: float
    ask_size: float
    mid_price: float
    spread: float
    inventory: float = 0.0  # Current position


@dataclass
class MarketMakingPosition:
    """Tracks a market making position."""

    market_id: str
    token_id: str
    outcome: str
    inventory: float = 0.0
    avg_buy_price: float = 0.0
    avg_sell_price: float = 0.0
    total_bought: float = 0.0
    total_sold: float = 0.0
    realized_pnl: float = 0.0
    bid_order_id: str = ""
    ask_order_id: str = ""


class MarketMakingStrategy(BaseStrategy):
    """Market making strategy.

    Places limit orders on both sides to capture spreads.
    Manages inventory to stay delta-neutral.
    """

    name = "market_making"
    description = "Provide liquidity and earn from bid-ask spreads"

    def __init__(self, settings: Settings, config: StrategyConfig | None = None) -> None:
        super().__init__(settings, config)
        self._session: aiohttp.ClientSession | None = None
        self._clob_client: Any = None
        self._mm_positions: dict[str, MarketMakingPosition] = {}
        self._active_quotes: dict[str, Quote] = {}

        # Strategy parameters
        self.target_spread = self.config.params.get("target_spread", 0.02)  # 2%
        self.min_spread = self.config.params.get("min_spread", 0.01)  # 1%
        self.quote_size = self.config.params.get("quote_size", 20.0)  # $20 per side
        self.max_inventory = self.config.params.get("max_inventory", 100.0)  # Max shares
        self.rebalance_threshold = self.config.params.get("rebalance_threshold", 0.3)  # 30%
        self.min_liquidity = self.config.params.get("min_liquidity", 10000)
        self.max_markets = self.config.params.get("max_markets", 5)

    async def initialize(self) -> None:
        """Initialize connections."""
        timeout = aiohttp.ClientTimeout(total=10, connect=5)
        self._session = aiohttp.ClientSession(timeout=timeout)

        self._usdc_balance: float = 0.0
        self._last_balance_check: float = 0.0
        self._order_error_cooldown: float = 0.0  # Cooldown after order errors
        self._consecutive_balance_failures: int = 0  # Track balance failures
        self._auto_disabled: bool = False  # Auto-disable on persistent low balance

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
                logger.info("Market making: CLOB client connected",
                           signature_type=self.settings.clob_signature_type,
                           funder=self.settings.polymarket_funder_address or "none")

                # Check initial balance
                self._update_balance()
            except Exception as e:
                logger.error(f"Failed to connect CLOB: {e}")
                raise

        logger.info(
            "Market making strategy initialized",
            target_spread=f"{self.target_spread:.1%}",
            quote_size=f"${self.quote_size:.2f}",
            max_markets=self.max_markets,
        )

    async def cleanup(self) -> None:
        """Cancel all quotes and close session."""
        # Cancel all active quotes
        for market_id, pos in self._mm_positions.items():
            if pos.bid_order_id:
                await self._cancel_order(pos.bid_order_id)
            if pos.ask_order_id:
                await self._cancel_order(pos.ask_order_id)

        if self._session:
            await self._session.close()
            self._session = None

        logger.info(
            "Market making cleaned up",
            total_pnl=f"${sum(p.realized_pnl for p in self._mm_positions.values()):.2f}",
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
            # Balance is in wei (6 decimals for USDC)
            balance_raw = int(result.get("balance", "0"))
            clob_balance = balance_raw / 1_000_000  # Convert to USDC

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
        # Refresh balance every 60 seconds
        if time.time() - self._last_balance_check > 60:
            self._update_balance()
        return self._usdc_balance >= required_usd

    async def scan(self) -> list[dict[str, Any]]:
        """Scan for market making opportunities."""
        if not self._session:
            return []

        opportunities = []

        try:
            # Get markets with good liquidity and volume
            markets = await self._fetch_mm_markets()

            for market in markets[: self.max_markets]:
                quote = await self._generate_quote(market)
                if quote:
                    opportunities.append(vars(quote))

        except Exception as e:
            logger.error(f"MM scan error: {e}")

        return opportunities

    async def execute(self, opportunity: dict[str, Any]) -> StrategyResult:
        """Place or update market making quotes."""
        start_time = time.perf_counter()

        try:
            market_id = opportunity["market_id"]

            # Check inventory limits
            pos = self._mm_positions.get(market_id)
            if pos and abs(pos.inventory) >= self.max_inventory:
                # Need to rebalance first
                return await self._rebalance_inventory(pos)

            # Place two-sided quote
            if self.settings.simulate:
                result = await self._simulate_quote(opportunity)
            else:
                result = await self._place_quotes(opportunity)

            result.execution_time_ms = (time.perf_counter() - start_time) * 1000
            return result

        except Exception as e:
            logger.exception("MM execution error")
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="error",
                error=str(e),
                execution_time_ms=(time.perf_counter() - start_time) * 1000,
            )

    async def _fetch_mm_markets(self) -> list[dict[str, Any]]:
        """Fetch markets suitable for market making."""
        assert self._session is not None

        try:
            params = {
                "active": "true",
                "closed": "false",
                "limit": 50,
                "order": "volume24hr",
                "ascending": "false",
            }

            async with self._session.get(f"{GAMMA_API_URL}/markets", params=params) as resp:
                if resp.status == 200:
                    markets = await resp.json()
                    # Filter: high volume, good liquidity, not about to expire
                    now = datetime.now(timezone.utc)
                    filtered = []

                    for m in markets:
                        liquidity = float(m.get("liquidityNum", 0))
                        if liquidity < self.min_liquidity:
                            continue

                        # Check expiry
                        end_str = m.get("endDate", "")
                        if end_str:
                            try:
                                end = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
                                if end - now < timedelta(hours=1):
                                    continue  # Too close to expiry
                            except ValueError:
                                pass

                        filtered.append(m)

                    return filtered
        except Exception as e:
            logger.debug(f"Failed to fetch MM markets: {e}")

        return []

    async def _generate_quote(self, market: dict[str, Any]) -> Quote | None:
        """Generate a two-sided quote for a market."""
        try:
            condition_id = market.get("conditionId", "")
            token_id = self.get_token_id(market, "Yes")

            if not condition_id or not token_id:
                return None

            # Get current mid price using robust parser
            mid_price = self.parse_price(market, "Yes")

            # SAFETY: Don't quote on extreme prices (too risky)
            if mid_price < 0.10 or mid_price > 0.90:
                logger.debug(f"Skipping market - extreme price {mid_price:.2f}")
                return None

            # Use configured spread (default 5%, but can be lower for more fills)
            effective_spread = self.target_spread
            half_spread = effective_spread / 2
            bid_price = max(0.01, mid_price - half_spread)
            ask_price = min(0.99, mid_price + half_spread)

            # SAFETY: Verify there's profit potential after fees (~0.5%)
            potential_profit_pct = (ask_price - bid_price) / bid_price
            if potential_profit_pct < 0.02:  # Need at least 2% to cover fees
                logger.debug(f"Skipping market - spread too tight {potential_profit_pct:.1%}")
                return None

            # Determine quote sizes based on inventory
            pos = self._mm_positions.get(market["id"])
            inventory = pos.inventory if pos else 0

            # SAFETY: Skip if already have too much inventory (risk limit)
            if abs(inventory) > self.max_inventory * 0.5:
                logger.debug(f"Skipping market - inventory too high {inventory:.1f}")
                return None

            # Skew sizes based on inventory (more aggressive on reducing side)
            inventory_ratio = inventory / self.max_inventory if self.max_inventory else 0

            # SAFETY: Use smaller quote sizes to limit exposure
            safe_quote_size = min(self.quote_size, 10.0)  # Max $10 per side
            bid_size = safe_quote_size * (1 - inventory_ratio * 0.5)
            ask_size = safe_quote_size * (1 + inventory_ratio * 0.5)

            return Quote(
                market_id=market.get("id", ""),
                condition_id=condition_id,
                question=market.get("question", ""),
                token_id=token_id,
                outcome="Yes",
                bid_price=bid_price,
                ask_price=ask_price,
                bid_size=bid_size / bid_price,  # Convert to shares
                ask_size=ask_size / ask_price,
                mid_price=mid_price,
                spread=ask_price - bid_price,
                inventory=inventory,
            )

        except Exception as e:
            logger.debug(f"Quote generation error: {e}")

        return None

    async def _simulate_quote(self, opportunity: dict[str, Any]) -> StrategyResult:
        """Simulate market making quote fills."""
        import random

        market_id = opportunity["market_id"]
        bid_price = opportunity["bid_price"]
        ask_price = opportunity["ask_price"]
        bid_size = opportunity["bid_size"]
        ask_size = opportunity["ask_size"]

        # Simulate random fills
        bid_filled = random.random() > 0.6  # 40% fill rate
        ask_filled = random.random() > 0.6

        # Initialize or get position
        if market_id not in self._mm_positions:
            self._mm_positions[market_id] = MarketMakingPosition(
                market_id=market_id,
                token_id=opportunity["token_id"],
                outcome=opportunity["outcome"],
            )

        pos = self._mm_positions[market_id]

        realized_pnl = 0.0

        if bid_filled:
            pos.inventory += bid_size
            pos.total_bought += bid_size
            pos.avg_buy_price = (
                (pos.avg_buy_price * (pos.total_bought - bid_size) + bid_price * bid_size)
                / pos.total_bought
                if pos.total_bought > 0
                else bid_price
            )

        if ask_filled and pos.inventory > 0:
            sell_amount = min(ask_size, pos.inventory)
            profit = (ask_price - pos.avg_buy_price) * sell_amount
            realized_pnl += profit
            pos.inventory -= sell_amount
            pos.total_sold += sell_amount
            pos.realized_pnl += profit

        if bid_filled or ask_filled:
            logger.info(
                "SIMULATED MM quote fill",
                market=opportunity["question"][:30],
                bid_filled=bid_filled,
                ask_filled=ask_filled,
                inventory=f"{pos.inventory:.1f}",
                pnl=f"${realized_pnl:.4f}",
            )

        return StrategyResult(
            success=True,
            strategy_name=self.name,
            action="quote",
            market_id=market_id,
            outcome=opportunity["outcome"],
            size_usd=opportunity["bid_size"] * bid_price,
            price=opportunity["mid_price"],
            expected_profit=opportunity["spread"] * min(bid_size, ask_size) / 2,
            actual_profit=realized_pnl,
            metadata={
                "bid_price": bid_price,
                "ask_price": ask_price,
                "spread": opportunity["spread"],
                "inventory": pos.inventory,
            },
        )

    async def _place_quotes(self, opportunity: dict[str, Any]) -> StrategyResult:
        """Place real market making quotes."""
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

        # Check if auto-disabled due to persistent low balance
        if self._auto_disabled:
            # Check every 5 minutes if balance has recovered
            if time.time() - self._last_balance_check > 300:
                self._update_balance()
                if self._usdc_balance >= self.quote_size * 2:
                    self._auto_disabled = False
                    self._consecutive_balance_failures = 0
                    logger.info(
                        "Market making re-enabled - balance recovered",
                        balance=f"${self._usdc_balance:.2f}",
                    )
                else:
                    # Stay disabled, don't log (avoid spam)
                    return StrategyResult(
                        success=False,
                        strategy_name=self.name,
                        action="disabled",
                        error="Auto-disabled due to low balance",
                    )
            else:
                return StrategyResult(
                    success=False,
                    strategy_name=self.name,
                    action="disabled",
                    error="Auto-disabled due to low balance",
                )

        # Check balance before placing orders
        required_balance = opportunity["bid_price"] * opportunity["bid_size"]
        if not self._has_sufficient_balance(required_balance):
            self._consecutive_balance_failures += 1

            # Auto-disable after 3 consecutive failures to stop spam
            if self._consecutive_balance_failures >= 3:
                self._auto_disabled = True
                logger.warning(
                    "Market making AUTO-DISABLED due to persistent low balance",
                    required=f"${required_balance:.2f}",
                    available=f"${self._usdc_balance:.2f}",
                    consecutive_failures=self._consecutive_balance_failures,
                )
                return StrategyResult(
                    success=False,
                    strategy_name=self.name,
                    action="disabled",
                    error=f"Auto-disabled: need ${required_balance:.2f}, have ${self._usdc_balance:.2f}",
                )

            # Log only on first few failures
            if self._consecutive_balance_failures <= 2:
                logger.warning(
                    "Insufficient balance for market making",
                    required=f"${required_balance:.2f}",
                    available=f"${self._usdc_balance:.2f}",
                )
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="skip",
                error=f"Insufficient balance: need ${required_balance:.2f}, have ${self._usdc_balance:.2f}",
            )

        # Reset failure count on successful balance check
        self._consecutive_balance_failures = 0

        try:
            from py_clob_client.clob_types import OrderArgs, OrderType
            from py_clob_client.order_builder.constants import BUY, SELL
            from py_clob_client.exceptions import PolyApiException

            market_id = opportunity["market_id"]

            # Cancel existing quotes
            if market_id in self._mm_positions:
                pos = self._mm_positions[market_id]
                if pos.bid_order_id:
                    await self._cancel_order(pos.bid_order_id)
                if pos.ask_order_id:
                    await self._cancel_order(pos.ask_order_id)
            else:
                self._mm_positions[market_id] = MarketMakingPosition(
                    market_id=market_id,
                    token_id=opportunity["token_id"],
                    outcome=opportunity["outcome"],
                )

            pos = self._mm_positions[market_id]

            # Place bid
            bid_order = OrderArgs(
                price=opportunity["bid_price"],
                size=opportunity["bid_size"],
                side=BUY,
                token_id=opportunity["token_id"],
            )
            bid_signed = self._clob_client.create_order(bid_order)

            try:
                bid_response = self._clob_client.post_order(bid_signed, OrderType.GTC)
                if bid_response.get("success"):
                    pos.bid_order_id = bid_response.get("orderID", "")
            except PolyApiException as e:
                error_msg = str(e)
                if "not enough balance" in error_msg.lower() or "allowance" in error_msg.lower():
                    logger.warning("CLOB order rejected - check Polymarket allowances are set")
                    # Set cooldown to avoid spamming failed orders
                    self._order_error_cooldown = time.time() + 300  # 5 minute cooldown
                    return StrategyResult(
                        success=False,
                        strategy_name=self.name,
                        action="skip",
                        error="CLOB order rejected - ensure allowances are set on Polymarket",
                    )
                raise

            # Place ask (if we have inventory)
            if pos.inventory > 0:
                ask_order = OrderArgs(
                    price=opportunity["ask_price"],
                    size=min(opportunity["ask_size"], pos.inventory),
                    side=SELL,
                    token_id=opportunity["token_id"],
                )
                ask_signed = self._clob_client.create_order(ask_order)
                try:
                    ask_response = self._clob_client.post_order(ask_signed, OrderType.GTC)
                    if ask_response.get("success"):
                        pos.ask_order_id = ask_response.get("orderID", "")
                except PolyApiException as e:
                    logger.warning(f"Failed to place ask order: {e}")

            return StrategyResult(
                success=True,
                strategy_name=self.name,
                action="quotes_placed",
                market_id=market_id,
                metadata={
                    "bid_order": pos.bid_order_id,
                    "ask_order": pos.ask_order_id,
                },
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
            logger.error(f"Quote placement error: {e}")
            return StrategyResult(
                success=False, strategy_name=self.name, action="error", error=str(e)
            )

    async def _rebalance_inventory(self, pos: MarketMakingPosition) -> StrategyResult:
        """Rebalance inventory by selling excess."""
        logger.info(
            "Rebalancing inventory",
            market=pos.market_id,
            inventory=f"{pos.inventory:.1f}",
        )

        # In real implementation, would place aggressive sell order
        return StrategyResult(
            success=False,
            strategy_name=self.name,
            action="rebalance_needed",
            market_id=pos.market_id,
            error=f"Inventory too high: {pos.inventory:.1f}",
        )

    async def _cancel_order(self, order_id: str) -> bool:
        """Cancel an order."""
        if not self._clob_client or self.settings.simulate:
            return True

        try:
            response = self._clob_client.cancel(order_id=order_id)
            return response.get("canceled", False)
        except Exception as e:
            logger.warning(f"Failed to cancel order {order_id}: {e}")
            return False

    def get_total_pnl(self) -> float:
        """Get total realized PnL from market making."""
        return sum(p.realized_pnl for p in self._mm_positions.values())
