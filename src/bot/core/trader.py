"""Trade execution via Polymarket CLOB."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Any

import structlog
from tenacity import retry, stop_after_attempt, wait_exponential

if TYPE_CHECKING:
    from bot.config import Settings
    from bot.core.ai_decider import TradingDecision
    from bot.core.market_matcher import Market

logger = structlog.get_logger()

# Polymarket CLOB API endpoints
CLOB_API_URL = "https://clob.polymarket.com"


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass
class Position:
    """Tracks a position in a market."""

    market_id: str
    token_id: str
    outcome: str
    size_usd: float
    avg_price: float
    shares: float
    opened_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class TradeResult:
    """Result of a trade execution."""

    success: bool
    order_id: str | None = None
    filled_size: float = 0.0
    avg_fill_price: float = 0.0
    error: str | None = None


class Trader:
    """Executes trades on Polymarket via CLOB API."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # Initialize from settings - will be overwritten by capital_manager sync if available
        # This ensures tests work while production uses actual balance from capital_manager
        self._bankroll: float = settings.initial_bankroll
        self._peak_bankroll: float = settings.initial_bankroll
        self._synced_from_capital_manager: bool = False
        self._positions: dict[str, Position] = {}
        self._trade_history: list[dict[str, Any]] = []
        self._clob_client: Any = None
        self._clob_available: bool = False  # Flag: True if py-clob-client imported successfully
        self._paused: bool = False
        self._redis_cache: Any = None  # Set by main.py for state persistence

    async def connect(self) -> None:
        """Initialize CLOB client connection (graceful if py-clob-client unavailable)."""
        if self.settings.simulate:
            self._clob_available = True  # Simulation doesn't need real CLOB
            logger.info("Trader connected in SIMULATION mode")
            return

        try:
            # Import py-clob-client
            from py_clob_client.client import ClobClient
            from py_clob_client.clob_types import ApiCreds

            # Initialize client with API credentials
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

            # Derive API credentials (modern API)
            self._clob_client.set_api_creds(self._clob_client.create_or_derive_api_creds())
            self._clob_available = True

            logger.info("Trader connected to CLOB API",
                       signature_type=self.settings.clob_signature_type,
                       funder=self.settings.polymarket_funder_address or "none")

        except ImportError as e:
            # Graceful degradation: py-clob-client or dependencies unavailable
            self._clob_available = False
            logger.warning(
                "py-clob-client unavailable - LIVE TRADING DISABLED",
                error=str(e),
                hint="Install compatible py-clob-client and py-order-utils versions",
            )
            # Don't raise - allow bot to start in observation mode
        except Exception as e:
            self._clob_available = False
            logger.warning(
                "CLOB connection failed - LIVE TRADING DISABLED",
                error=str(e),
            )
            # Don't raise - allow bot to start in observation mode

    async def disconnect(self) -> None:
        """Close connections."""
        self._clob_client = None
        logger.info("Trader disconnected")

    def is_clob_available(self) -> bool:
        """Check if CLOB client is available for live trading."""
        return self._clob_available

    async def cancel_order(self, order_id: str) -> bool:
        """Cancel a pending order.

        Args:
            order_id: The order ID to cancel

        Returns:
            True if cancelled successfully
        """
        if self.settings.simulate:
            logger.info("SIMULATED order cancel", order_id=order_id[:20])
            return True

        if not self._clob_client:
            logger.error("Cannot cancel order - CLOB client not connected")
            return False

        try:
            response = self._clob_client.cancel(order_id)
            if response and response.get("canceled", []):
                logger.info("Order cancelled", order_id=order_id[:20])
                return True
            else:
                logger.warning("Order cancel failed", order_id=order_id[:20], response=response)
                return False
        except Exception as e:
            logger.error("Order cancel error", order_id=order_id[:20], error=str(e))
            return False

    async def cancel_all_orders(self) -> int:
        """Cancel all pending orders.

        Returns:
            Number of orders cancelled
        """
        if self.settings.simulate:
            logger.info("SIMULATED cancel all orders")
            return 0

        if not self._clob_client:
            logger.error("Cannot cancel orders - CLOB client not connected")
            return 0

        try:
            response = self._clob_client.cancel_all()
            cancelled = len(response.get("canceled", [])) if response else 0
            if cancelled > 0:
                logger.info("Cancelled all pending orders", count=cancelled)
            return cancelled
        except Exception as e:
            logger.error("Cancel all orders failed", error=str(e))
            return 0

    async def cancel_market_orders(self, market_id: str) -> int:
        """Cancel all pending orders for a specific market.

        Args:
            market_id: Market identifier

        Returns:
            Number of orders cancelled
        """
        if self.settings.simulate:
            logger.info("SIMULATED cancel market orders", market_id=market_id[:20])
            return 0

        if not self._clob_client:
            return 0

        try:
            # Get all orders and filter by market
            orders = self._clob_client.get_orders()
            cancelled = 0
            for order in orders or []:
                if order.get("market") == market_id or order.get("asset_id") == market_id:
                    if order.get("status") in ("OPEN", "PARTIAL"):
                        if await self.cancel_order(order.get("orderID", order.get("id", ""))):
                            cancelled += 1
            return cancelled
        except Exception as e:
            logger.error("Cancel market orders failed", market_id=market_id[:20], error=str(e))
            return 0

    @property
    def total_exposure(self) -> float:
        """Current total exposure as fraction of bankroll."""
        if self._bankroll <= 0:
            return 1.0
        total = sum(p.size_usd for p in self._positions.values())
        return total / self._bankroll

    @property
    def current_drawdown(self) -> float:
        """Current drawdown from peak."""
        if self._peak_bankroll <= 0:
            return 0.0
        return 1.0 - (self._bankroll / self._peak_bankroll)

    @property
    def is_paused(self) -> bool:
        """Check if trading is paused due to drawdown."""
        return self._paused

    def pause(self) -> None:
        """Pause trading."""
        self._paused = True
        logger.info("Trading paused")

    def resume(self) -> None:
        """Resume trading."""
        self._paused = False
        logger.info("Trading resumed")

    def check_drawdown(self) -> bool:
        """Check drawdown and pause if threshold exceeded.

        Returns:
            True if trading should continue, False if paused.
        """
        if self.current_drawdown >= self.settings.drawdown_pause_pct:
            if not self._paused:
                logger.warning(
                    "DRAWDOWN LIMIT REACHED - Trading paused",
                    drawdown=f"{self.current_drawdown:.1%}",
                    threshold=f"{self.settings.drawdown_pause_pct:.1%}",
                )
                self._paused = True
            return False
        return True

    async def execute(self, market: Market, decision: TradingDecision) -> TradeResult:
        """Execute a trade based on the AI decision.

        Args:
            market: The market to trade.
            decision: The AI's trading decision.

        Returns:
            TradeResult with execution details.
        """
        # CRITICAL: Check if balance is too low to trade
        if self._bankroll < 5.0:
            logger.warning(
                "Balance too low to trade",
                bankroll=f"${self._bankroll:.2f}",
                min_required="$5.00",
            )
            return TradeResult(success=False, error=f"Balance too low: ${self._bankroll:.2f}")

        # Check if we already have a position in this market (prevent duplicates)
        if self.has_position(market.id):
            logger.debug("Skipping trade - already have position", market_id=market.id[:20])
            return TradeResult(success=False, error="Position already exists in this market")

        # Check if paused
        if self._paused:
            return TradeResult(success=False, error="Trading paused due to drawdown")

        # Check drawdown
        if not self.check_drawdown():
            return TradeResult(success=False, error="Drawdown limit exceeded")

        # Check exposure limits
        if self.total_exposure >= self.settings.max_exposure_pct:
            logger.warning("Max exposure reached, skipping trade")
            return TradeResult(success=False, error="Max exposure reached")

        # Calculate position size
        size_usd = self._calculate_size(decision)
        if size_usd < 1.0:  # Minimum $1 trade
            return TradeResult(success=False, error="Position size too small")

        # Determine outcome and token
        outcome_idx = 0 if decision.decision == "yes" else 1
        outcome = market.outcomes[outcome_idx] if outcome_idx < len(market.outcomes) else "Yes"
        token_id = market.outcome_tokens[outcome_idx] if outcome_idx < len(market.outcome_tokens) else ""

        # Get current price
        current_price = market.current_prices.get(outcome, 0.5)

        if self.settings.simulate:
            return await self._simulate_trade(market, outcome, token_id, size_usd, current_price, decision)

        # Check if CLOB client is available for live trading
        if not self._clob_available:
            logger.warning(
                "CLOB client unavailable - trade skipped (observation mode)",
                market=market.question[:50],
                decision=decision.decision,
                size=f"${size_usd:.2f}",
            )
            return TradeResult(
                success=False,
                error="CLOB client unavailable (py-clob-client import failed)",
            )

        return await self._execute_real_trade(market, outcome, token_id, size_usd, current_price, decision)

    async def _simulate_trade(
        self,
        market: Market,
        outcome: str,
        token_id: str,
        size_usd: float,
        price: float,
        decision: TradingDecision,
    ) -> TradeResult:
        """Simulate a trade without real execution."""
        import random

        # Ensure price is a float (API sometimes returns strings or lists)
        if isinstance(price, (list, tuple)):
            price = float(price[0]) if price else 0.5
        elif isinstance(price, str):
            try:
                price = float(price)
            except ValueError:
                price = 0.5
        else:
            price = float(price) if price else 0.5

        # Simulate slippage (0.5-2%)
        slippage = random.uniform(0.005, 0.02)
        fill_price = price * (1 + slippage)  # Worse price for buys

        shares = size_usd / fill_price

        # Record position
        position = Position(
            market_id=market.id,
            token_id=token_id,
            outcome=outcome,
            size_usd=size_usd,
            avg_price=fill_price,
            shares=shares,
        )
        self._positions[market.id] = position

        # Persist to Redis
        await self.save_position_to_redis(market.id)

        # Log trade
        logger.info(
            "SIMULATED trade executed",
            market=market.question[:40],
            outcome=outcome,
            size_usd=f"${size_usd:.2f}",
            price=f"{fill_price:.3f}",
            shares=f"{shares:.2f}",
            confidence=f"{decision.confidence:.2f}",
            rr_ratio=f"{decision.rr_ratio:.1f}",
        )

        self._record_trade(market, outcome, size_usd, fill_price, shares, simulated=True)

        return TradeResult(
            success=True,
            order_id=f"SIM-{market.id[:8]}",
            filled_size=size_usd,
            avg_fill_price=fill_price,
        )

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=5),
        reraise=True,
    )
    async def _execute_real_trade(
        self,
        market: Market,
        outcome: str,
        token_id: str,
        size_usd: float,
        price: float,
        decision: TradingDecision,
    ) -> TradeResult:
        """Execute a real trade via CLOB API."""
        if not self._clob_client:
            return TradeResult(success=False, error="CLOB client not connected")

        try:
            from py_clob_client.clob_types import OrderArgs, OrderType
            from py_clob_client.order_builder.constants import BUY

            # Ensure price is a float (API sometimes returns strings or lists)
            if isinstance(price, (list, tuple)):
                price = float(price[0]) if price else 0.5
            elif isinstance(price, str):
                try:
                    price = float(price)
                except ValueError:
                    price = 0.5
            else:
                price = float(price) if price else 0.5

            # Calculate shares to buy
            # Add small buffer for price movement
            limit_price = min(price * 1.02, 0.99)  # Max 2% above current, cap at 0.99
            shares = size_usd / limit_price

            # Build order
            order_args = OrderArgs(
                price=limit_price,
                size=shares,
                side=BUY,
                token_id=token_id,
            )

            # Create and sign order
            signed_order = self._clob_client.create_order(order_args)

            # Post order
            response = self._clob_client.post_order(signed_order, OrderType.GTC)

            if response.get("success"):
                order_id = response.get("orderID", "")

                # Record position
                position = Position(
                    market_id=market.id,
                    token_id=token_id,
                    outcome=outcome,
                    size_usd=size_usd,
                    avg_price=limit_price,
                    shares=shares,
                )
                self._positions[market.id] = position

                # Persist to Redis
                await self.save_position_to_redis(market.id)

                logger.info(
                    "Trade executed",
                    order_id=order_id,
                    market=market.question[:40],
                    outcome=outcome,
                    size_usd=f"${size_usd:.2f}",
                    price=f"{limit_price:.3f}",
                )

                self._record_trade(market, outcome, size_usd, limit_price, shares, simulated=False)

                return TradeResult(
                    success=True,
                    order_id=order_id,
                    filled_size=size_usd,
                    avg_fill_price=limit_price,
                )
            else:
                error = response.get("errorMsg", "Unknown error")
                logger.error("Order failed", error=error)
                return TradeResult(success=False, error=error)

        except Exception as e:
            logger.exception("Trade execution failed")
            return TradeResult(success=False, error=str(e))

    def _calculate_size(self, decision: TradingDecision) -> float:
        """Calculate position size in USD using Kelly criterion.

        Uses multiple safety caps:
        1. AI suggested size (already conservative)
        2. Max position percentage from settings
        3. Remaining exposure room
        4. Kelly fraction scaling
        5. Confidence scaling
        6. Absolute cap based on current bankroll (CRITICAL safety)
        """
        from bot.utils.kelly import kelly_from_market_price

        # Base size from AI suggestion, capped by max position
        ai_size_pct = min(decision.size_pct, self.settings.max_position_pct)

        # Also check remaining exposure room
        remaining_exposure = self.settings.max_exposure_pct - self.total_exposure
        size_pct = min(ai_size_pct, remaining_exposure)

        # Apply Kelly fraction multiplier
        size_pct *= self.settings.kelly_fraction

        # Scale by confidence
        size_pct *= decision.confidence

        # Calculate raw size
        raw_size = self._bankroll * size_pct

        # CRITICAL: Apply absolute caps based on actual bankroll
        # Never exceed 15% of current bankroll for any single position
        max_single_position = self._bankroll * 0.15
        # Also cap at $50 for safety during low balance situations
        absolute_cap = min(max_single_position, 50.0)

        final_size = min(raw_size, absolute_cap)

        # Log if we had to cap the position
        if final_size < raw_size:
            logger.debug(
                "Position size capped for safety",
                raw_size=f"${raw_size:.2f}",
                final_size=f"${final_size:.2f}",
                bankroll=f"${self._bankroll:.2f}",
                cap_reason="max_single_position" if raw_size > max_single_position else "absolute_cap",
            )

        return final_size

    def _record_trade(
        self,
        market: Market,
        outcome: str,
        size_usd: float,
        price: float,
        shares: float,
        simulated: bool,
    ) -> None:
        """Record trade in history."""
        self._trade_history.append({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "market_id": market.id,
            "market_question": market.question,
            "outcome": outcome,
            "size_usd": size_usd,
            "price": price,
            "shares": shares,
            "simulated": simulated,
        })

    def update_bankroll(self, pnl: float) -> None:
        """Update bankroll with P&L and track peak."""
        self._bankroll += pnl
        if self._bankroll > self._peak_bankroll:
            self._peak_bankroll = self._bankroll

    def set_bankroll(self, bankroll: float, peak: float | None = None) -> None:
        """Set bankroll directly (for syncing with capital manager).

        Args:
            bankroll: Current balance
            peak: Peak balance (if None, only updates peak if bankroll is higher)
        """
        self._bankroll = bankroll

        # If peak is explicitly provided, use it (initial sync from capital_manager)
        if peak is not None:
            self._peak_bankroll = peak
        # Otherwise, only update peak if new bankroll is higher (compounding)
        elif bankroll > self._peak_bankroll:
            self._peak_bankroll = bankroll

    def get_bankroll(self) -> float:
        """Get current bankroll."""
        return self._bankroll

    def get_stats(self) -> dict[str, Any]:
        """Get trading statistics."""
        return {
            "bankroll": self._bankroll,
            "peak_bankroll": self._peak_bankroll,
            "drawdown": f"{self.current_drawdown:.1%}",
            "exposure": f"{self.total_exposure:.1%}",
            "positions": len(self._positions),
            "total_trades": len(self._trade_history),
            "paused": self._paused,
        }

    def set_redis_cache(self, redis_cache: Any) -> None:
        """Set Redis cache for state persistence."""
        self._redis_cache = redis_cache

    def has_position(self, market_id: str) -> bool:
        """Check if we already have a position in this market.

        Args:
            market_id: Market identifier

        Returns:
            True if position exists
        """
        return market_id in self._positions

    def get_position(self, market_id: str) -> Position | None:
        """Get position for a market if it exists."""
        return self._positions.get(market_id)

    async def load_existing_positions(self) -> int:
        """Load existing positions from Redis and Polymarket API.

        Returns:
            Number of positions loaded
        """
        loaded = 0

        # First, try to load from Redis (our persisted state)
        if self._redis_cache:
            try:
                saved_positions = await self._redis_cache.load_all_positions()
                for market_id, pos_data in saved_positions.items():
                    if market_id not in self._positions:
                        self._positions[market_id] = Position(
                            market_id=pos_data.get("market_id", market_id),
                            token_id=pos_data.get("token_id", ""),
                            outcome=pos_data.get("outcome", ""),
                            size_usd=float(pos_data.get("size_usd", 0)),
                            avg_price=float(pos_data.get("avg_price", 0)),
                            shares=float(pos_data.get("shares", 0)),
                        )
                        loaded += 1
                if loaded > 0:
                    logger.info("Loaded positions from Redis", count=loaded)
            except Exception as e:
                logger.warning("Failed to load positions from Redis", error=str(e))

        # Then, fetch from Polymarket API for live positions (if not simulating)
        if not self.settings.simulate and self._clob_client:
            try:
                api_positions = await self._fetch_api_positions()
                for pos in api_positions:
                    market_id = pos.get("asset_id") or pos.get("market_id", "")
                    if market_id and market_id not in self._positions:
                        self._positions[market_id] = Position(
                            market_id=market_id,
                            token_id=pos.get("token_id", ""),
                            outcome=pos.get("outcome", ""),
                            size_usd=float(pos.get("size", 0)),
                            avg_price=float(pos.get("avg_price", 0)),
                            shares=float(pos.get("amount", 0)),
                        )
                        loaded += 1
                if api_positions:
                    logger.info("Loaded positions from API", count=len(api_positions))
            except Exception as e:
                logger.warning("Failed to load positions from API", error=str(e))

        if loaded > 0:
            total_exposure = sum(p.size_usd for p in self._positions.values())
            logger.info(
                "Total positions loaded",
                count=len(self._positions),
                exposure=f"${total_exposure:.2f}",
            )

        return loaded

    async def _fetch_api_positions(self) -> list[dict[str, Any]]:
        """Fetch open positions from Polymarket API."""
        if not self._clob_client:
            return []

        positions = []
        try:
            # Try to get open orders
            orders = self._clob_client.get_orders()
            if orders:
                for order in orders:
                    if order.get("status") in ("OPEN", "PARTIAL"):
                        positions.append({
                            "market_id": order.get("market") or order.get("asset_id", ""),
                            "token_id": order.get("token_id", ""),
                            "outcome": order.get("side", ""),
                            "size": float(order.get("original_size", 0)) * float(order.get("price", 0)),
                            "avg_price": float(order.get("price", 0)),
                            "amount": float(order.get("original_size", 0)),
                        })
        except Exception as e:
            logger.debug("Could not fetch orders from API", error=str(e))

        return positions

    async def save_position_to_redis(self, market_id: str) -> None:
        """Save a position to Redis for persistence."""
        if not self._redis_cache:
            return

        position = self._positions.get(market_id)
        if position:
            await self._redis_cache.save_position(market_id, {
                "market_id": position.market_id,
                "token_id": position.token_id,
                "outcome": position.outcome,
                "size_usd": position.size_usd,
                "avg_price": position.avg_price,
                "shares": position.shares,
                "opened_at": position.opened_at.isoformat(),
            })

    async def remove_position_from_redis(self, market_id: str) -> None:
        """Remove a position from Redis (when closed)."""
        if self._redis_cache:
            await self._redis_cache.delete_position(market_id)

    async def close_position(self, market_id: str, pnl: float = 0.0, reason: str = "resolved") -> bool:
        """Close a position and update tracking.

        Args:
            market_id: Market identifier
            pnl: Profit/loss for this position
            reason: Why position was closed (resolved, manual, stale, etc.)

        Returns:
            True if position was closed successfully
        """
        if market_id not in self._positions:
            return False

        position = self._positions[market_id]
        logger.info(
            "Closing position",
            market_id=market_id[:20],
            outcome=position.outcome,
            size_usd=f"${position.size_usd:.2f}",
            pnl=f"${pnl:.2f}",
            reason=reason,
        )

        # Remove from tracking
        del self._positions[market_id]

        # Remove from Redis
        await self.remove_position_from_redis(market_id)

        # Update bankroll with P&L
        if pnl != 0:
            self.update_bankroll(pnl)

        return True

    def get_all_positions(self) -> dict[str, Position]:
        """Get all current positions."""
        return self._positions.copy()

    async def check_position_prices(self, market_matcher: Any) -> dict[str, dict[str, Any]]:
        """Check current prices for all open positions.

        Returns:
            Dict of market_id -> {current_price, unrealized_pnl, pnl_pct, market_status}
        """
        results = {}

        for market_id, position in self._positions.items():
            try:
                # Get market from cache or fetch
                market = await market_matcher.get_market_by_id(market_id)

                if market is None:
                    # Market no longer available - may have resolved
                    results[market_id] = {
                        "current_price": 0.0,
                        "unrealized_pnl": 0.0,
                        "pnl_pct": 0.0,
                        "status": "unavailable",
                        "should_close": True,
                        "close_reason": "market_unavailable",
                    }
                    continue

                # Get current price for our outcome
                current_price = market.current_prices.get(position.outcome, 0.5)

                # Calculate unrealized P&L
                # If we sell now at current_price, we get: shares * current_price
                # We paid: shares * avg_price = size_usd
                current_value = position.shares * current_price
                unrealized_pnl = current_value - position.size_usd
                pnl_pct = (unrealized_pnl / position.size_usd * 100) if position.size_usd > 0 else 0

                # Determine status and if we should close
                status = "open"
                should_close = False
                close_reason = ""

                # Check if market resolved
                if market.resolved_outcome:
                    status = "resolved"
                    should_close = True
                    close_reason = f"market_resolved:{market.resolved_outcome}"
                    # Calculate actual P&L based on resolution
                    if market.resolved_outcome == position.outcome:
                        unrealized_pnl = position.shares * 1.0 - position.size_usd  # Won
                    else:
                        unrealized_pnl = -position.size_usd  # Lost

                # Check if market is expired
                elif market.is_expired():
                    status = "expired"
                    should_close = True
                    close_reason = "market_expired"

                # Take profit: > 50% gain
                elif pnl_pct >= 50:
                    should_close = True
                    close_reason = f"take_profit:{pnl_pct:.1f}%"

                # Stop loss: > 40% loss
                elif pnl_pct <= -40:
                    should_close = True
                    close_reason = f"stop_loss:{pnl_pct:.1f}%"

                # Exit if price moved to extreme (very likely to win/lose)
                elif current_price >= 0.95 and position.outcome == "Yes":
                    should_close = True
                    close_reason = "high_confidence_exit"
                elif current_price <= 0.05 and position.outcome == "No":
                    should_close = True
                    close_reason = "high_confidence_exit"

                results[market_id] = {
                    "current_price": current_price,
                    "unrealized_pnl": unrealized_pnl,
                    "pnl_pct": pnl_pct,
                    "status": status,
                    "should_close": should_close,
                    "close_reason": close_reason,
                    "market": market,
                }

            except Exception as e:
                logger.warning(f"Failed to check position {market_id[:20]}: {e}")
                results[market_id] = {
                    "current_price": 0.0,
                    "unrealized_pnl": 0.0,
                    "pnl_pct": 0.0,
                    "status": "error",
                    "should_close": False,
                    "close_reason": "",
                }

        return results

    async def execute_position_exit(
        self,
        market_id: str,
        position: Position,
        current_price: float,
        reason: str,
    ) -> dict[str, Any]:
        """Execute an exit from a position (sell).

        Args:
            market_id: Market identifier
            position: Position to close
            current_price: Current market price
            reason: Why we're exiting

        Returns:
            Result dict with success, pnl, etc.
        """
        result = {
            "success": False,
            "pnl": 0.0,
            "filled_price": 0.0,
            "error": None,
        }

        try:
            if self.settings.simulate:
                # Simulate the exit
                # Add some slippage for realism
                slippage = 0.01  # 1% slippage
                fill_price = current_price * (1 - slippage)
                proceeds = position.shares * fill_price
                pnl = proceeds - position.size_usd

                logger.info(
                    "SIMULATED position exit",
                    market_id=market_id[:30],
                    outcome=position.outcome,
                    shares=f"{position.shares:.2f}",
                    entry_price=f"${position.avg_price:.3f}",
                    exit_price=f"${fill_price:.3f}",
                    pnl=f"${pnl:.2f}",
                    reason=reason,
                )

                result["success"] = True
                result["pnl"] = pnl
                result["filled_price"] = fill_price

            else:
                # Real trade execution
                if not self._clob_available or not self._clob_client:
                    result["error"] = "CLOB client not available (py-clob-client import failed)"
                    logger.warning(
                        "Cannot exit position - CLOB unavailable",
                        market_id=market_id[:30],
                        shares=f"{position.shares:.2f}",
                    )
                    return result

                from py_clob_client.clob_types import OrderArgs
                from py_clob_client.order_builder.constants import SELL

                # Create sell order
                sell_order = OrderArgs(
                    price=current_price * 0.99,  # Slightly below market for fill
                    size=position.shares,
                    side=SELL,
                    token_id=position.token_id,
                )

                signed_order = self._clob_client.create_order(sell_order)
                resp = self._clob_client.post_order(signed_order)

                if resp and resp.get("success"):
                    fill_price = float(resp.get("avg_price", current_price))
                    proceeds = position.shares * fill_price
                    pnl = proceeds - position.size_usd

                    logger.info(
                        "Position exit executed",
                        market_id=market_id[:30],
                        outcome=position.outcome,
                        pnl=f"${pnl:.2f}",
                        reason=reason,
                    )

                    result["success"] = True
                    result["pnl"] = pnl
                    result["filled_price"] = fill_price
                else:
                    result["error"] = resp.get("error", "Unknown error")

        except Exception as e:
            logger.error(f"Position exit failed: {e}")
            result["error"] = str(e)

        # Close the position in tracking if successful
        if result["success"]:
            await self.close_position(market_id, pnl=result["pnl"], reason=reason)

        return result

    def get_position_summary(self) -> dict[str, Any]:
        """Get summary of all positions for display."""
        if not self._positions:
            return {
                "count": 0,
                "total_invested": 0.0,
                "positions": [],
            }

        positions_list = []
        total_invested = 0.0

        for market_id, pos in self._positions.items():
            positions_list.append({
                "market_id": market_id[:30],
                "outcome": pos.outcome,
                "size": f"${pos.size_usd:.2f}",
                "shares": f"{pos.shares:.2f}",
                "entry_price": f"${pos.avg_price:.3f}",
                "age_hours": (datetime.now(timezone.utc) - pos.opened_at).total_seconds() / 3600,
            })
            total_invested += pos.size_usd

        return {
            "count": len(self._positions),
            "total_invested": total_invested,
            "positions": positions_list,
        }
