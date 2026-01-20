"""Multi-Market Arbitrage Strategy.

Exploit divergences in correlated or related markets by hedging imbalances,
locking in profits without predicting outcomes.

Features:
- Identify correlated markets (same event, related outcomes)
- Detect price divergences
- Execute hedged positions across markets
- Statistical arbitrage on related events
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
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
class CorrelatedMarketPair:
    """A pair of correlated markets."""

    market_a_id: str
    market_b_id: str
    market_a_question: str
    market_b_question: str
    correlation_type: str  # same_event, related, inverse
    market_a_yes_price: float
    market_b_yes_price: float
    expected_correlation: float  # Expected price relationship
    actual_divergence: float  # Current divergence from expected
    profit_opportunity: float
    confidence: float
    # Token IDs for trading
    market_a_yes_token: str = ""
    market_a_no_token: str = ""
    market_b_yes_token: str = ""
    market_b_no_token: str = ""


@dataclass
class MultiArbPosition:
    """Position in multi-market arbitrage."""

    pair: CorrelatedMarketPair
    market_a_order_id: str
    market_b_order_id: str
    market_a_outcome: str
    market_b_outcome: str
    market_a_size: float
    market_b_size: float
    total_cost: float
    expected_profit: float
    opened_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class MultiMarketArbStrategy(BaseStrategy):
    """Multi-market arbitrage strategy.

    Finds correlated markets and profits from price divergences.
    """

    name = "multi_arb"
    description = "Exploit price divergences in correlated markets"

    def __init__(self, settings: Settings, config: StrategyConfig | None = None) -> None:
        super().__init__(settings, config)
        self._session: aiohttp.ClientSession | None = None
        self._clob_client: Any = None
        self._market_cache: dict[str, dict] = {}
        self._correlation_pairs: list[CorrelatedMarketPair] = []

        # Strategy parameters
        self.min_divergence = self.config.params.get("min_divergence", 0.05)  # 5%
        self.max_divergence = self.config.params.get("max_divergence", 0.30)  # 30%
        self.position_size = self.config.params.get("position_size", 50.0)
        self.min_correlation = self.config.params.get("min_correlation", 0.7)

        # Keywords for finding related markets
        self._correlation_keywords = [
            # Political
            ("trump", "republican"),
            ("biden", "democrat"),
            ("election", "vote"),
            # Crypto
            ("bitcoin", "btc"),
            ("ethereum", "eth"),
            # Economic
            ("fed", "interest rate"),
            ("inflation", "cpi"),
        ]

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
            "Multi-market arbitrage initialized",
            min_divergence=f"{self.min_divergence:.0%}",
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
        """Scan for multi-market arbitrage opportunities."""
        if not self._session:
            return []

        opportunities = []

        try:
            # Fetch all active markets
            markets = await self._fetch_markets()
            self._market_cache = {m["id"]: m for m in markets}

            # Find correlated pairs
            pairs = self._find_correlated_pairs(markets)

            # Analyze each pair for arbitrage
            for pair in pairs:
                if pair.profit_opportunity > 0 and pair.confidence >= 0.5:
                    opportunities.append(vars(pair))

            # Sort by profit opportunity
            opportunities.sort(key=lambda x: x["profit_opportunity"], reverse=True)

        except Exception as e:
            logger.error(f"Multi-arb scan error: {e}")

        return opportunities[:10]

    async def execute(self, opportunity: dict[str, Any]) -> StrategyResult:
        """Execute multi-market arbitrage."""
        start_time = time.perf_counter()

        try:
            if self.settings.simulate:
                result = await self._simulate_arb(opportunity)
            else:
                result = await self._execute_arb(opportunity)

            result.execution_time_ms = (time.perf_counter() - start_time) * 1000
            return result

        except Exception as e:
            logger.exception("Multi-arb execution error")
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="error",
                error=str(e),
            )

    async def _fetch_markets(self) -> list[dict[str, Any]]:
        """Fetch active markets."""
        assert self._session is not None

        try:
            params = {"active": "true", "closed": "false", "limit": 200}

            async with self._session.get(f"{GAMMA_API_URL}/markets", params=params) as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception as e:
            logger.debug(f"Failed to fetch markets: {e}")

        return []

    def _find_correlated_pairs(
        self, markets: list[dict[str, Any]]
    ) -> list[CorrelatedMarketPair]:
        """Find pairs of correlated markets."""
        pairs = []
        seen = set()

        for i, market_a in enumerate(markets):
            for market_b in markets[i + 1 :]:
                pair_key = tuple(sorted([market_a["id"], market_b["id"]]))
                if pair_key in seen:
                    continue

                # Check for correlation
                correlation = self._check_correlation(market_a, market_b)
                if correlation:
                    seen.add(pair_key)
                    pairs.append(correlation)

        return pairs

    def _check_correlation(
        self, market_a: dict, market_b: dict
    ) -> CorrelatedMarketPair | None:
        """Check if two markets are correlated."""
        q_a = market_a.get("question", "").lower()
        q_b = market_b.get("question", "").lower()

        # Check for keyword matches
        correlation_type = None
        expected_correlation = 0.0

        for kw1, kw2 in self._correlation_keywords:
            if (kw1 in q_a and kw2 in q_b) or (kw2 in q_a and kw1 in q_b):
                correlation_type = "related"
                expected_correlation = 0.7
                break

        # Check for same event (similar questions)
        if not correlation_type:
            common_words = set(q_a.split()) & set(q_b.split())
            if len(common_words) >= 3:
                correlation_type = "same_event"
                expected_correlation = 0.9

        if not correlation_type:
            return None

        # Get prices using robust parser
        yes_a = self.parse_price(market_a, "Yes")
        yes_b = self.parse_price(market_b, "Yes")

        # Calculate divergence
        # For correlated markets, prices should move together
        if correlation_type == "same_event":
            expected_diff = 0  # Should be equal
            actual_diff = abs(yes_a - yes_b)
        else:
            # For related markets, check relative difference
            expected_diff = 0.1  # Some difference expected
            actual_diff = abs(yes_a - yes_b)

        divergence = abs(actual_diff - expected_diff)

        # Check if divergence is tradeable
        if divergence < self.min_divergence or divergence > self.max_divergence:
            return None

        # Calculate profit opportunity
        # If prices should be equal but differ, we can profit by buying low/selling high
        profit_opportunity = divergence * 0.5  # Conservative estimate

        # Calculate confidence
        liquidity_a = float(market_a.get("liquidityNum", 0))
        liquidity_b = float(market_b.get("liquidityNum", 0))
        min_liquidity = min(liquidity_a, liquidity_b)
        confidence = min(min_liquidity / 10000, 1.0) * expected_correlation

        # Extract token IDs from market data
        tokens_a = market_a.get("tokens", [])
        tokens_b = market_b.get("tokens", [])

        # Get YES and NO token IDs for each market
        token_a_yes = ""
        token_a_no = ""
        token_b_yes = ""
        token_b_no = ""

        for token in tokens_a:
            outcome = token.get("outcome", "").lower()
            if outcome == "yes":
                token_a_yes = token.get("token_id", "")
            elif outcome == "no":
                token_a_no = token.get("token_id", "")

        for token in tokens_b:
            outcome = token.get("outcome", "").lower()
            if outcome == "yes":
                token_b_yes = token.get("token_id", "")
            elif outcome == "no":
                token_b_no = token.get("token_id", "")

        return CorrelatedMarketPair(
            market_a_id=market_a["id"],
            market_b_id=market_b["id"],
            market_a_question=market_a.get("question", ""),
            market_b_question=market_b.get("question", ""),
            correlation_type=correlation_type,
            market_a_yes_price=yes_a,
            market_b_yes_price=yes_b,
            expected_correlation=expected_correlation,
            actual_divergence=divergence,
            profit_opportunity=profit_opportunity,
            confidence=confidence,
            market_a_yes_token=token_a_yes,
            market_a_no_token=token_a_no,
            market_b_yes_token=token_b_yes,
            market_b_no_token=token_b_no,
        )

    async def _simulate_arb(self, opportunity: dict[str, Any]) -> StrategyResult:
        """Simulate multi-market arbitrage."""
        import random

        # Determine which side to buy/sell
        yes_a = opportunity["market_a_yes_price"]
        yes_b = opportunity["market_b_yes_price"]

        # Buy lower priced, sell higher priced (or hedge)
        if yes_a < yes_b:
            buy_market = "a"
            buy_price = yes_a
            hedge_price = 1 - yes_b  # NO on market B
        else:
            buy_market = "b"
            buy_price = yes_b
            hedge_price = 1 - yes_a

        total_cost = self.position_size
        shares = total_cost / (buy_price + hedge_price)
        expected_profit = shares * opportunity["profit_opportunity"]

        # Simulate outcome
        correlation_held = random.random() < opportunity["expected_correlation"]

        if correlation_held:
            # Correlation held, profit from convergence
            actual_profit = expected_profit * random.uniform(0.8, 1.2)
        else:
            # Correlation broke, could win or lose
            actual_profit = expected_profit * random.uniform(-0.5, 1.5)

        logger.info(
            "SIMULATED multi-arb trade",
            type=opportunity["correlation_type"],
            market_a=opportunity["market_a_question"][:30],
            market_b=opportunity["market_b_question"][:30],
            divergence=f"{opportunity['actual_divergence']:.2%}",
            profit=f"${actual_profit:.2f}",
        )

        return StrategyResult(
            success=True,
            strategy_name=self.name,
            action="multi_arb",
            market_id=f"{opportunity['market_a_id']}|{opportunity['market_b_id']}",
            size_usd=total_cost,
            expected_profit=expected_profit,
            actual_profit=actual_profit,
            metadata={
                "correlation_type": opportunity["correlation_type"],
                "divergence": opportunity["actual_divergence"],
                "correlation_held": correlation_held,
            },
        )

    async def _execute_arb(self, opportunity: dict[str, Any]) -> StrategyResult:
        """Execute real multi-market arbitrage."""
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

            # Determine which side to buy/sell
            yes_a = opportunity["market_a_yes_price"]
            yes_b = opportunity["market_b_yes_price"]

            # Get token IDs
            token_a_yes = opportunity.get("market_a_yes_token")
            token_a_no = opportunity.get("market_a_no_token")
            token_b_yes = opportunity.get("market_b_yes_token")
            token_b_no = opportunity.get("market_b_no_token")

            if not all([token_a_yes, token_b_yes]):
                return StrategyResult(
                    success=False,
                    strategy_name=self.name,
                    action="skip",
                    error="Missing token IDs for multi-arb",
                )

            # Buy lower priced YES, hedge with NO on other market
            if yes_a < yes_b:
                buy_token = token_a_yes
                buy_price = yes_a
                hedge_token = token_b_no
                hedge_price = 1 - yes_b
            else:
                buy_token = token_b_yes
                buy_price = yes_b
                hedge_token = token_a_no
                hedge_price = 1 - yes_a

            # Calculate sizes
            half_position = self.position_size / 2
            buy_shares = half_position / buy_price
            hedge_shares = half_position / hedge_price

            # Place buy order (FOK for immediate fill or cancel)
            buy_args = OrderArgs(
                price=min(buy_price * 1.02, 0.99),  # 2% slippage buffer
                size=buy_shares,
                side=BUY,
                token_id=buy_token,
            )

            buy_signed = self._clob_client.create_order(buy_args)
            buy_response = self._clob_client.post_order(buy_signed, OrderType.FOK)

            if not buy_response.get("success"):
                return StrategyResult(
                    success=False,
                    strategy_name=self.name,
                    action="skip",
                    error=f"Buy order failed: {buy_response.get('errorMsg', 'unknown')}",
                )

            # Place hedge order
            hedge_args = OrderArgs(
                price=min(hedge_price * 1.02, 0.99),
                size=hedge_shares,
                side=BUY,
                token_id=hedge_token,
            )

            hedge_signed = self._clob_client.create_order(hedge_args)
            hedge_response = self._clob_client.post_order(hedge_signed, OrderType.FOK)

            if not hedge_response.get("success"):
                # Buy succeeded but hedge failed - log warning
                logger.warning(
                    "Multi-arb hedge failed, position unbalanced",
                    buy_order=buy_response.get("orderID"),
                    error=hedge_response.get("errorMsg"),
                )

            total_cost = self.position_size
            expected_profit = (buy_shares + hedge_shares) * opportunity["profit_opportunity"]

            logger.info(
                "Multi-arb trade executed",
                type=opportunity["correlation_type"],
                market_a=opportunity["market_a_question"][:30],
                market_b=opportunity["market_b_question"][:30],
                divergence=f"{opportunity['actual_divergence']:.2%}",
                cost=f"${total_cost:.2f}",
            )

            return StrategyResult(
                success=True,
                strategy_name=self.name,
                action="multi_arb",
                market_id=f"{opportunity['market_a_id']}|{opportunity['market_b_id']}",
                size_usd=total_cost,
                expected_profit=expected_profit,
                actual_profit=0.0,  # Will be calculated on resolution
            )

        except Exception as e:
            logger.exception("Multi-arb execution error")
            return StrategyResult(
                success=False,
                strategy_name=self.name,
                action="error",
                error=str(e),
            )
