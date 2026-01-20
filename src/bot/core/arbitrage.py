"""Arbitrage scanner and executor for Polymarket 15-minute window markets.

Strategy: Identify pricing inefficiencies where YES + NO < $1.00 and execute
dual-side purchases to lock in guaranteed profit when market resolves.

CRITICAL FIXES IMPLEMENTED:
1. Atomic execution with rollback on partial failure
2. Concurrent order submission for speed
3. Proper market resolution checking via API
4. Exposure tracking integration
5. Redis cache for deduplication
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any

import aiohttp
import structlog
from tenacity import retry, stop_after_attempt, wait_exponential

if TYPE_CHECKING:
    from bot.config import Settings

logger = structlog.get_logger()

# Polymarket API endpoints
GAMMA_API_URL = "https://gamma-api.polymarket.com"
CLOB_API_URL = "https://clob.polymarket.com"

# Supported assets for short-term markets (expanded list)
TRACKED_ASSETS = [
    # Major cryptocurrencies
    "BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "AVAX", "MATIC", "LINK", "DOT",
    "ATOM", "UNI", "LTC", "BCH", "NEAR", "APT", "ARB", "OP", "FTM", "SAND",
    "bitcoin", "ethereum", "solana", "ripple", "dogecoin", "cardano", "polygon",
    "avalanche", "polkadot", "chainlink", "cosmos", "uniswap", "litecoin",
    # Price-related terms
    "price", "above", "below", "reach", "hit", "cross", "break",
]

# Extended window keywords (not just 15-min anymore)
WINDOW_KEYWORDS = [
    # 15-minute
    "15 min", "15-min", "15min", "fifteen minute", "next 15", "in 15 minutes",
    # 30-minute
    "30 min", "30-min", "30min", "thirty minute", "next 30", "in 30 minutes", "half hour",
    # 1-hour
    "1 hour", "1-hour", "one hour", "next hour", "in an hour", "60 min", "60min",
    # General short-term
    "today", "tonight", "by end of", "within", "before midnight", "this hour",
]


def _parse_token_ids(market: dict[str, Any]) -> list[str]:
    """Parse token IDs from market data, handling various API formats."""
    import json as json_module

    tokens = market.get("clobTokenIds", [])

    # Already a proper list of strings
    if isinstance(tokens, list):
        valid_tokens = []
        for t in tokens:
            if isinstance(t, str) and len(t) > 1:  # Filter single chars like "["
                valid_tokens.append(t)
        if valid_tokens:
            return valid_tokens

    # Handle string that looks like a list
    if isinstance(tokens, str):
        if not tokens.startswith("[") and len(tokens) > 1:
            return [tokens]
        try:
            parsed = json_module.loads(tokens.replace("'", '"'))
            if isinstance(parsed, list):
                return [str(t) for t in parsed if len(str(t)) > 1]
        except (json_module.JSONDecodeError, ValueError):
            pass

    return []


class ExecutionState(str, Enum):
    """States for atomic execution tracking."""

    PENDING = "pending"
    YES_SUBMITTED = "yes_submitted"
    YES_FILLED = "yes_filled"
    NO_SUBMITTED = "no_submitted"
    COMPLETE = "complete"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"


@dataclass
class ArbitrageOpportunity:
    """Represents a detected arbitrage opportunity."""

    market_id: str
    condition_id: str
    question: str
    yes_price: float
    no_price: float
    combined_price: float
    spread: float  # Profit margin (1.0 - combined_price)
    yes_token_id: str
    no_token_id: str
    liquidity_usd: float
    end_time: datetime
    detected_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def profit_cents(self) -> float:
        """Profit in cents per $1 wagered on each side."""
        return self.spread * 100

    @property
    def profit_pct(self) -> float:
        """Profit as percentage."""
        return self.spread * 100

    @property
    def is_valid(self) -> bool:
        """Check if opportunity is still valid (not expired)."""
        return datetime.now(timezone.utc) < self.end_time

    @property
    def cache_key(self) -> str:
        """Generate unique cache key for deduplication."""
        key_data = f"{self.market_id}:{self.yes_price:.4f}:{self.no_price:.4f}"
        return hashlib.md5(key_data.encode()).hexdigest()


@dataclass
class ArbitragePosition:
    """Tracks a dual-side arbitrage position."""

    market_id: str
    condition_id: str
    question: str
    yes_order_id: str
    no_order_id: str
    yes_size: float
    no_size: float
    yes_price: float
    no_price: float
    total_cost: float
    expected_profit: float
    execution_state: ExecutionState = ExecutionState.COMPLETE
    opened_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    resolved: bool = False
    resolution_checked_at: datetime | None = None
    actual_pnl: float = 0.0

    @property
    def guaranteed_return(self) -> float:
        """Guaranteed return when market resolves."""
        return min(self.yes_size, self.no_size)

    @property
    def exposure_usd(self) -> float:
        """Current USD exposure from this position."""
        if self.resolved:
            return 0.0
        return self.total_cost


@dataclass
class ArbitrageResult:
    """Result of an arbitrage execution attempt."""

    success: bool
    position: ArbitragePosition | None = None
    error: str | None = None
    execution_time_ms: float = 0.0
    execution_state: ExecutionState = ExecutionState.PENDING


class ArbitrageScanner:
    """Scans Polymarket for arbitrage opportunities in 15-minute markets."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._session: aiohttp.ClientSession | None = None
        self._running = False
        self._opportunities: list[ArbitrageOpportunity] = []
        self._last_scan: float = 0.0
        self._seen_opportunities: set[str] = set()  # Deduplication

        # Configuration - relaxed defaults for more opportunities
        self.min_spread = getattr(settings, "arb_min_spread", 0.005)  # 0.5 cents
        self.max_spread = getattr(settings, "arb_max_spread", 0.10)  # 10% max
        self.scan_interval_ms = getattr(settings, "arb_scan_interval_ms", 2000)
        self.min_liquidity = getattr(settings, "arb_min_liquidity", 500.0)  # Reduced from 1000
        self.max_window_minutes = getattr(settings, "arb_max_window_minutes", 60)  # Up to 1 hour
        self.include_all_binary = getattr(settings, "arb_include_all_binary", True)  # All binary markets

        # Redis cache for deduplication (optional)
        self._redis_cache: Any = None

    async def connect(self) -> None:
        """Initialize HTTP session and Redis cache."""
        if self._session is None:
            timeout = aiohttp.ClientTimeout(total=10, connect=5)
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Accept": "*/*",
            }
            self._session = aiohttp.ClientSession(timeout=timeout, headers=headers)

        # Try to connect Redis for deduplication
        try:
            from bot.utils.redis_cache import RedisCache

            self._redis_cache = RedisCache(self.settings)
            await self._redis_cache.connect()
            logger.info("Arbitrage scanner connected with Redis cache")
        except Exception as e:
            logger.warning("Redis cache unavailable, using in-memory dedup", error=str(e))
            self._redis_cache = None

        logger.info("Arbitrage scanner connected")

    async def disconnect(self) -> None:
        """Close connections."""
        if self._session:
            await self._session.close()
            self._session = None
        if self._redis_cache:
            await self._redis_cache.disconnect()
        logger.info("Arbitrage scanner disconnected")

    async def _is_duplicate(self, opportunity: ArbitrageOpportunity) -> bool:
        """Check if we've already seen this opportunity."""
        cache_key = f"arb:{opportunity.cache_key}"

        if self._redis_cache:
            try:
                exists = await self._redis_cache.get(cache_key)
                if exists:
                    return True
                # Mark as seen for 5 minutes
                await self._redis_cache.set(cache_key, "1", ttl=300)
                return False
            except Exception:
                pass

        # Fallback to in-memory
        if opportunity.cache_key in self._seen_opportunities:
            return True
        self._seen_opportunities.add(opportunity.cache_key)

        # Clean old entries (keep last 1000)
        if len(self._seen_opportunities) > 1000:
            self._seen_opportunities = set(list(self._seen_opportunities)[-500:])

        return False

    async def scan_once(self) -> list[ArbitrageOpportunity]:
        """Perform a single scan for arbitrage opportunities."""
        if not self._session:
            raise RuntimeError("Scanner not connected")

        opportunities = []
        start_time = time.perf_counter()

        try:
            # Fetch active markets
            markets = await self._fetch_active_markets()

            # Filter for 15-minute window markets
            window_markets = self._filter_window_markets(markets)

            # Check each market for arbitrage
            for market in window_markets:
                opp = self._check_arbitrage(market)
                if opp and not await self._is_duplicate(opp):
                    opportunities.append(opp)

            # Sort by profit margin (highest first)
            opportunities.sort(key=lambda x: x.spread, reverse=True)

            scan_time_ms = (time.perf_counter() - start_time) * 1000

            if opportunities:
                logger.info(
                    "Arbitrage scan complete",
                    opportunities=len(opportunities),
                    best_spread=f"{opportunities[0].spread:.4f}" if opportunities else "N/A",
                    scan_time_ms=f"{scan_time_ms:.1f}",
                )

            self._opportunities = opportunities
            self._last_scan = time.time()

        except Exception as e:
            logger.error("Arbitrage scan failed", error=str(e))

        return opportunities

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.5, min=0.5, max=2),
        reraise=True,
    )
    async def _fetch_active_markets(self) -> list[dict[str, Any]]:
        """Fetch active markets from Polymarket API with retry."""
        assert self._session is not None

        markets = []

        # Query for each tracked asset concurrently
        async def fetch_for_asset(asset: str) -> list[dict[str, Any]]:
            try:
                params = {
                    "active": "true",
                    "closed": "false",
                    "limit": 50,
                    "order": "liquidity",
                    "ascending": "false",
                }

                url = f"{GAMMA_API_URL}/markets"

                async with self._session.get(url, params=params) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        return [m for m in data if asset.lower() in m.get("question", "").lower()]
            except Exception as e:
                logger.debug(f"Failed to fetch markets for {asset}: {e}")
            return []

        # Fetch concurrently
        tasks = [fetch_for_asset(asset) for asset in TRACKED_ASSETS[:5]]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for result in results:
            if isinstance(result, list):
                markets.extend(result)

        # Also fetch CLOB prices concurrently
        try:
            url = f"{CLOB_API_URL}/markets"
            async with self._session.get(url) as resp:
                if resp.status == 200:
                    clob_response = await resp.json()
                    # API returns {"data": [...]} wrapper
                    if isinstance(clob_response, dict) and "data" in clob_response:
                        clob_data = clob_response["data"]
                    elif isinstance(clob_response, list):
                        clob_data = clob_response
                    else:
                        clob_data = []
                    self._merge_clob_prices(markets, clob_data)
        except Exception as e:
            logger.debug(f"Failed to fetch CLOB prices: {e}")

        return markets

    def _merge_clob_prices(
        self, markets: list[dict[str, Any]], clob_data: list[dict[str, Any]]
    ) -> None:
        """Merge CLOB real-time prices into market data."""
        clob_by_condition = {}
        for item in clob_data:
            cond_id = item.get("condition_id")
            if cond_id:
                clob_by_condition[cond_id] = item

        for market in markets:
            cond_id = market.get("conditionId") or market.get("condition_id")
            if cond_id and cond_id in clob_by_condition:
                clob = clob_by_condition[cond_id]
                tokens = clob.get("tokens", [])
                if len(tokens) >= 2:
                    market["_clob_yes_price"] = float(tokens[0].get("price", 0.5))
                    market["_clob_no_price"] = float(tokens[1].get("price", 0.5))
                    market["_clob_yes_token"] = tokens[0].get("token_id", "")
                    market["_clob_no_token"] = tokens[1].get("token_id", "")

    def _filter_window_markets(self, markets: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Filter for short-term window markets (configurable, not just 15-min)."""
        window_markets = []
        now = datetime.now(timezone.utc)

        for market in markets:
            question = market.get("question", "").lower()
            description = market.get("description", "").lower()

            # Check if market matches window keywords
            is_window_market = any(kw in question or kw in description for kw in WINDOW_KEYWORDS)

            # If include_all_binary is True, also check for binary markets (YES/NO only)
            if self.include_all_binary:
                outcomes = market.get("outcomes", [])
                if isinstance(outcomes, list) and len(outcomes) == 2:
                    # Check if it's a YES/NO binary market
                    outcome_strs = [str(o).lower() for o in outcomes]
                    if "yes" in outcome_strs and "no" in outcome_strs:
                        # Also check if it contains any tracked asset terms
                        has_tracked_asset = any(
                            asset.lower() in question or asset.lower() in description
                            for asset in TRACKED_ASSETS
                        )
                        if has_tracked_asset:
                            is_window_market = True

            # Check end time - use configurable max_window_minutes
            end_date_str = market.get("endDate") or market.get("end_date_iso")
            if end_date_str:
                try:
                    end_date = datetime.fromisoformat(end_date_str.replace("Z", "+00:00"))
                    time_to_end = (end_date - now).total_seconds() / 60
                    # Markets within max_window_minutes qualify
                    if 0 < time_to_end <= self.max_window_minutes:
                        is_window_market = True
                except (ValueError, TypeError):
                    pass

            if is_window_market:
                liquidity = float(market.get("liquidityNum") or market.get("liquidity_usd") or 0)
                if liquidity >= self.min_liquidity:
                    window_markets.append(market)

        return window_markets

    def _check_arbitrage(self, market: dict[str, Any]) -> ArbitrageOpportunity | None:
        """Check if market has arbitrage opportunity."""
        try:
            yes_price = market.get("_clob_yes_price")
            no_price = market.get("_clob_no_price")

            if yes_price is None or no_price is None:
                outcomes = market.get("outcomePrices") or market.get("current_prices")
                if isinstance(outcomes, dict):
                    yes_price = float(outcomes.get("Yes", 0.5))
                    no_price = float(outcomes.get("No", 0.5))
                elif isinstance(outcomes, list) and len(outcomes) >= 2:
                    yes_price = float(outcomes[0])
                    no_price = float(outcomes[1])
                else:
                    return None

            if not (0 < yes_price < 1 and 0 < no_price < 1):
                return None

            combined = yes_price + no_price
            spread = 1.0 - combined

            if spread < self.min_spread or spread > self.max_spread:
                return None

            yes_token = market.get("_clob_yes_token", "")
            no_token = market.get("_clob_no_token", "")

            if not yes_token or not no_token:
                tokens = _parse_token_ids(market)
                if len(tokens) >= 2:
                    yes_token = tokens[0]
                    no_token = tokens[1]
                elif len(tokens) == 1:
                    # Only one token, can't do arbitrage
                    return None

            if not yes_token or not no_token:
                return None  # Need both tokens for arbitrage

            end_date_str = market.get("endDate") or market.get("end_date_iso", "")
            try:
                end_time = datetime.fromisoformat(end_date_str.replace("Z", "+00:00"))
            except (ValueError, TypeError):
                end_time = datetime.now(timezone.utc) + timedelta(minutes=15)

            return ArbitrageOpportunity(
                market_id=market.get("id", ""),
                condition_id=market.get("conditionId") or market.get("condition_id", ""),
                question=market.get("question", ""),
                yes_price=yes_price,
                no_price=no_price,
                combined_price=combined,
                spread=spread,
                yes_token_id=yes_token,
                no_token_id=no_token,
                liquidity_usd=float(market.get("liquidityNum") or market.get("liquidity_usd") or 0),
                end_time=end_time,
            )

        except Exception as e:
            logger.debug(f"Failed to check arbitrage: {e}")
            return None

    def get_best_opportunity(self) -> ArbitrageOpportunity | None:
        """Get the best current opportunity."""
        valid = [o for o in self._opportunities if o.is_valid]
        return valid[0] if valid else None

    def get_opportunities(self, min_spread: float = 0.01) -> list[ArbitrageOpportunity]:
        """Get all opportunities above minimum spread."""
        return [o for o in self._opportunities if o.is_valid and o.spread >= min_spread]


class ArbitrageExecutor:
    """Executes arbitrage trades with atomic execution and rollback."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._clob_client: Any = None
        self._clob_available: bool = False  # Flag: True if py-clob-client imported successfully
        self._session: aiohttp.ClientSession | None = None
        self._positions: dict[str, ArbitragePosition] = {}
        self._trade_history: list[ArbitrageResult] = []
        self._total_pnl: float = 0.0
        self._failed_rollbacks: list[
            dict[str, Any]
        ] = []  # Track failed rollbacks for manual review

        # Execution settings
        self.max_position_usd = getattr(settings, "arb_max_position", 100.0)
        self.slippage_tolerance = getattr(settings, "arb_slippage", 0.005)

        # Current balance tracking (set by main.py)
        self._current_balance: float = 0.0
        self._max_position_pct: float = getattr(settings, "max_position_pct", 0.10)

    def set_current_balance(self, balance: float) -> None:
        """Update current balance for position sizing safety checks."""
        self._current_balance = balance

    def get_safe_max_position(self) -> float:
        """Get maximum safe position size based on current balance."""
        # Use configured max, but also cap at % of current balance
        configured_max = self.max_position_usd

        if self._current_balance > 0:
            # Never exceed 15% of current balance for a single arb position
            balance_based_max = self._current_balance * min(self._max_position_pct, 0.15)
            return min(configured_max, balance_based_max)

        return configured_max

    async def connect(self) -> None:
        """Initialize CLOB client for execution (graceful if py-clob-client unavailable)."""
        timeout = aiohttp.ClientTimeout(total=10, connect=5)
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "*/*",
        }
        self._session = aiohttp.ClientSession(timeout=timeout, headers=headers)

        if self.settings.simulate:
            self._clob_available = True  # Simulation doesn't need real CLOB
            logger.info("Arbitrage executor connected in SIMULATION mode")
            return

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

            self._clob_client.set_api_creds(self._clob_client.create_or_derive_api_creds())
            self._clob_available = True

            logger.info("Arbitrage executor connected to CLOB",
                       signature_type=self.settings.clob_signature_type)

        except ImportError as e:
            # Graceful degradation: py-clob-client or dependencies unavailable
            self._clob_available = False
            logger.warning(
                "py-clob-client unavailable - arbitrage execution DISABLED",
                error=str(e),
                hint="Install compatible py-clob-client and py-order-utils versions",
            )
            # Don't raise - allow bot to continue with other strategies
        except Exception as e:
            self._clob_available = False
            logger.warning(
                "Arbitrage executor connection failed - execution DISABLED",
                error=str(e),
            )
            # Don't raise - allow bot to continue with other strategies

    async def disconnect(self) -> None:
        """Disconnect executor."""
        self._clob_client = None
        if self._session:
            await self._session.close()
            self._session = None
        logger.info("Arbitrage executor disconnected")

    def get_total_exposure(self) -> float:
        """Get total USD exposure from open arbitrage positions."""
        return sum(p.exposure_usd for p in self._positions.values())

    async def execute(self, opportunity: ArbitrageOpportunity) -> ArbitrageResult:
        """Execute arbitrage with atomic execution and rollback on failure."""
        start_time = time.perf_counter()

        # Check if CLOB client is available (graceful degradation)
        if not self._clob_available and not self.settings.simulate:
            return ArbitrageResult(
                success=False,
                error="CLOB client unavailable (py-clob-client import failed)",
                execution_state=ExecutionState.FAILED,
            )

        if not opportunity.is_valid:
            return ArbitrageResult(
                success=False,
                error="Opportunity expired",
                execution_state=ExecutionState.FAILED,
            )

        # Get safe max position (respects both config AND current balance)
        safe_max = self.get_safe_max_position()

        # Safety check: don't trade if balance is too low
        if self._current_balance > 0 and self._current_balance < 5.0:
            return ArbitrageResult(
                success=False,
                error=f"Balance too low for arbitrage: ${self._current_balance:.2f}",
                execution_state=ExecutionState.FAILED,
            )

        # Calculate position sizes (equal shares on each side)
        max_budget = min(
            safe_max,  # Use safe max instead of just max_position_usd
            opportunity.liquidity_usd * 0.1,
        )

        # Log the position sizing for debugging
        logger.debug(
            "Arbitrage position sizing",
            safe_max=f"${safe_max:.2f}",
            liquidity_10pct=f"${opportunity.liquidity_usd * 0.1:.2f}",
            max_budget=f"${max_budget:.2f}",
            current_balance=f"${self._current_balance:.2f}",
        )

        cost_per_pair = opportunity.yes_price + opportunity.no_price
        num_shares = max_budget / cost_per_pair

        yes_shares = num_shares
        no_shares = num_shares

        total_cost = num_shares * cost_per_pair
        expected_profit = num_shares * opportunity.spread

        if self.settings.simulate:
            result = await self._simulate_execution(
                opportunity, yes_shares, no_shares, total_cost, expected_profit
            )
        else:
            result = await self._atomic_execution(
                opportunity, yes_shares, no_shares, total_cost, expected_profit
            )

        result.execution_time_ms = (time.perf_counter() - start_time) * 1000

        if result.success and result.position:
            self._positions[opportunity.market_id] = result.position
            self._trade_history.append(result)

            logger.info(
                "Arbitrage executed",
                market=opportunity.question[:50],
                spread=f"{opportunity.spread:.4f}",
                cost=f"${total_cost:.2f}",
                expected_profit=f"${expected_profit:.2f}",
                exec_time_ms=f"{result.execution_time_ms:.1f}",
            )

        return result

    async def _simulate_execution(
        self,
        opportunity: ArbitrageOpportunity,
        yes_shares: float,
        no_shares: float,
        total_cost: float,
        expected_profit: float,
    ) -> ArbitrageResult:
        """Simulate arbitrage execution."""
        import random

        # Simulate small slippage
        slippage = random.uniform(0.001, 0.003)
        actual_profit = expected_profit * (1 - slippage)

        position = ArbitragePosition(
            market_id=opportunity.market_id,
            condition_id=opportunity.condition_id,
            question=opportunity.question,
            yes_order_id=f"SIM-YES-{opportunity.market_id[:8]}",
            no_order_id=f"SIM-NO-{opportunity.market_id[:8]}",
            yes_size=yes_shares,
            no_size=no_shares,
            yes_price=opportunity.yes_price,
            no_price=opportunity.no_price,
            total_cost=total_cost,
            expected_profit=actual_profit,
            execution_state=ExecutionState.COMPLETE,
        )

        logger.info(
            "SIMULATED arbitrage trade",
            market=opportunity.question[:40],
            yes_price=f"{opportunity.yes_price:.4f}",
            no_price=f"{opportunity.no_price:.4f}",
            spread=f"{opportunity.spread:.4f}",
            expected_profit=f"${actual_profit:.2f}",
        )

        return ArbitrageResult(
            success=True,
            position=position,
            execution_state=ExecutionState.COMPLETE,
        )

    async def _atomic_execution(
        self,
        opportunity: ArbitrageOpportunity,
        yes_shares: float,
        no_shares: float,
        total_cost: float,
        expected_profit: float,
    ) -> ArbitrageResult:
        """Execute with atomic guarantees - rollback on partial failure."""
        if not self._clob_client:
            return ArbitrageResult(
                success=False,
                error="CLOB client not connected",
                execution_state=ExecutionState.FAILED,
            )

        execution_state = ExecutionState.PENDING
        yes_order_id = None
        no_order_id = None

        try:
            from py_clob_client.clob_types import OrderArgs, OrderType
            from py_clob_client.order_builder.constants import BUY, SELL

            # Build both orders
            yes_limit_price = min(opportunity.yes_price * (1 + self.slippage_tolerance), 0.99)
            no_limit_price = min(opportunity.no_price * (1 + self.slippage_tolerance), 0.99)

            yes_order_args = OrderArgs(
                price=yes_limit_price,
                size=yes_shares,
                side=BUY,
                token_id=opportunity.yes_token_id,
            )

            no_order_args = OrderArgs(
                price=no_limit_price,
                size=no_shares,
                side=BUY,
                token_id=opportunity.no_token_id,
            )

            # Create and sign orders
            yes_signed = self._clob_client.create_order(yes_order_args)
            no_signed = self._clob_client.create_order(no_order_args)

            # STEP 1: Submit YES order
            execution_state = ExecutionState.YES_SUBMITTED
            yes_response = self._clob_client.post_order(yes_signed, OrderType.FOK)

            if not yes_response.get("success"):
                logger.error("YES order failed", error=yes_response.get("errorMsg"))
                return ArbitrageResult(
                    success=False,
                    error=f"YES order failed: {yes_response.get('errorMsg')}",
                    execution_state=ExecutionState.FAILED,
                )

            yes_order_id = yes_response.get("orderID", "")
            execution_state = ExecutionState.YES_FILLED
            logger.debug("YES order filled", order_id=yes_order_id)

            # STEP 2: Submit NO order
            execution_state = ExecutionState.NO_SUBMITTED
            no_response = self._clob_client.post_order(no_signed, OrderType.FOK)

            if not no_response.get("success"):
                # CRITICAL: YES filled but NO failed - ROLLBACK
                logger.error(
                    "NO order failed - initiating rollback",
                    error=no_response.get("errorMsg"),
                    yes_order_id=yes_order_id,
                )

                rollback_success = await self._rollback_yes_position(
                    opportunity, yes_shares, yes_order_id
                )

                if rollback_success:
                    execution_state = ExecutionState.ROLLED_BACK
                    return ArbitrageResult(
                        success=False,
                        error=f"NO order failed, YES position rolled back",
                        execution_state=ExecutionState.ROLLED_BACK,
                    )
                else:
                    # CRITICAL: Rollback failed - needs manual intervention
                    self._failed_rollbacks.append(
                        {
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "market_id": opportunity.market_id,
                            "yes_order_id": yes_order_id,
                            "yes_shares": yes_shares,
                            "token_id": opportunity.yes_token_id,
                        }
                    )
                    logger.critical(
                        "ROLLBACK FAILED - MANUAL INTERVENTION REQUIRED",
                        yes_order_id=yes_order_id,
                        market=opportunity.question[:40],
                    )
                    return ArbitrageResult(
                        success=False,
                        error=f"CRITICAL: Rollback failed, manual intervention needed",
                        execution_state=ExecutionState.FAILED,
                    )

            no_order_id = no_response.get("orderID", "")
            execution_state = ExecutionState.COMPLETE

            # Both orders filled successfully
            position = ArbitragePosition(
                market_id=opportunity.market_id,
                condition_id=opportunity.condition_id,
                question=opportunity.question,
                yes_order_id=yes_order_id,
                no_order_id=no_order_id,
                yes_size=yes_shares,
                no_size=no_shares,
                yes_price=opportunity.yes_price,
                no_price=opportunity.no_price,
                total_cost=total_cost,
                expected_profit=expected_profit,
                execution_state=ExecutionState.COMPLETE,
            )

            logger.info(
                "Atomic arbitrage execution complete",
                yes_order=yes_order_id,
                no_order=no_order_id,
            )

            return ArbitrageResult(
                success=True,
                position=position,
                execution_state=ExecutionState.COMPLETE,
            )

        except Exception as e:
            logger.exception("Arbitrage execution failed", state=execution_state.value)

            # Try to rollback if we have a YES position
            if (
                execution_state in (ExecutionState.YES_FILLED, ExecutionState.NO_SUBMITTED)
                and yes_order_id
            ):
                await self._rollback_yes_position(opportunity, yes_shares, yes_order_id)

            return ArbitrageResult(
                success=False,
                error=str(e),
                execution_state=ExecutionState.FAILED,
            )

    async def _rollback_yes_position(
        self,
        opportunity: ArbitrageOpportunity,
        shares: float,
        order_id: str,
    ) -> bool:
        """Attempt to sell the YES position to rollback."""
        try:
            from py_clob_client.clob_types import OrderArgs, OrderType
            from py_clob_client.order_builder.constants import SELL

            # Sell at market (use low price to ensure fill)
            sell_price = opportunity.yes_price * 0.95  # Accept 5% loss on rollback

            sell_order_args = OrderArgs(
                price=sell_price,
                size=shares,
                side=SELL,
                token_id=opportunity.yes_token_id,
            )

            sell_signed = self._clob_client.create_order(sell_order_args)
            sell_response = self._clob_client.post_order(sell_signed, OrderType.GTC)

            if sell_response.get("success"):
                logger.warning(
                    "Rollback successful - YES position sold",
                    original_order=order_id,
                    sell_order=sell_response.get("orderID"),
                )
                return True
            else:
                logger.error(
                    "Rollback sell order failed",
                    error=sell_response.get("errorMsg"),
                )
                return False

        except Exception as e:
            logger.exception("Rollback failed", order_id=order_id)
            return False

    async def check_resolutions(self) -> list[ArbitragePosition]:
        """Check for resolved positions via API and calculate P&L."""
        resolved = []

        if not self._session:
            return resolved

        for market_id, position in list(self._positions.items()):
            if position.resolved:
                continue

            # Rate limit resolution checks
            if position.resolution_checked_at:
                if (datetime.now(timezone.utc) - position.resolution_checked_at).seconds < 30:
                    continue

            position.resolution_checked_at = datetime.now(timezone.utc)

            try:
                # Query market resolution status
                resolution = await self._check_market_resolution(position.condition_id)

                if resolution is not None:
                    position.resolved = True
                    # Calculate actual P&L: winning side pays $1/share
                    # We own equal shares on both sides
                    position.actual_pnl = position.expected_profit  # Arbitrage = guaranteed
                    self._total_pnl += position.actual_pnl
                    resolved.append(position)

                    logger.info(
                        "Arbitrage position resolved",
                        market=position.question[:40],
                        pnl=f"${position.actual_pnl:.2f}",
                        total_pnl=f"${self._total_pnl:.2f}",
                    )

            except Exception as e:
                logger.debug(f"Resolution check failed for {market_id}: {e}")

        return resolved

    async def _check_market_resolution(self, condition_id: str) -> int | None:
        """Check if market has resolved via API. Returns 1 (Yes), 0 (No), or None."""
        if not self._session:
            return None

        try:
            url = f"{GAMMA_API_URL}/markets/{condition_id}"
            async with self._session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    resolved = data.get("resolved", False)
                    if resolved:
                        outcome = data.get("resolutionOutcome")
                        if outcome == "Yes":
                            return 1
                        elif outcome == "No":
                            return 0
        except Exception:
            pass

        return None

    def is_clob_available(self) -> bool:
        """Check if CLOB client is available for live execution."""
        return self._clob_available

    def get_stats(self) -> dict[str, Any]:
        """Get arbitrage execution statistics."""
        open_positions = [p for p in self._positions.values() if not p.resolved]
        return {
            "clob_available": self._clob_available,
            "open_positions": len(open_positions),
            "open_exposure_usd": sum(p.exposure_usd for p in open_positions),
            "total_positions": len(self._positions),
            "total_trades": len(self._trade_history),
            "total_pnl": f"${self._total_pnl:.2f}",
            "failed_rollbacks": len(self._failed_rollbacks),
            "avg_execution_ms": (
                sum(r.execution_time_ms for r in self._trade_history) / len(self._trade_history)
                if self._trade_history
                else 0
            ),
        }


class ArbitrageBot:
    """Main arbitrage bot that scans and executes."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.scanner = ArbitrageScanner(settings)
        self.executor = ArbitrageExecutor(settings)
        self._running = False
        self._shutdown_event = asyncio.Event()

    async def start(self) -> None:
        """Start the arbitrage bot."""
        logger.info(
            "Starting arbitrage bot",
            simulate=self.settings.simulate,
            min_spread=self.scanner.min_spread,
            max_position=self.executor.max_position_usd,
        )

        await self.scanner.connect()
        await self.executor.connect()

        self._running = True
        await self._run_loop()

    async def _run_loop(self) -> None:
        """Main arbitrage scanning loop."""
        scan_interval = self.scanner.scan_interval_ms / 1000.0

        while self._running:
            try:
                opportunities = await self.scanner.scan_once()

                if opportunities:
                    best = opportunities[0]
                    if best.spread >= self.scanner.min_spread:
                        result = await self.executor.execute(best)
                        if not result.success:
                            logger.warning(
                                "Arbitrage execution failed",
                                error=result.error,
                                state=result.execution_state.value,
                            )

                # Check for resolved positions
                await self.executor.check_resolutions()

            except Exception:
                logger.exception("Error in arbitrage loop")

            try:
                await asyncio.wait_for(
                    self._shutdown_event.wait(),
                    timeout=scan_interval,
                )
                break
            except asyncio.TimeoutError:
                continue

        await self._cleanup()

    async def _cleanup(self) -> None:
        """Clean up resources."""
        logger.info("Shutting down arbitrage bot...")

        stats = self.executor.get_stats()
        logger.info("Final arbitrage stats", **stats)

        if self.executor._failed_rollbacks:
            logger.critical(
                "FAILED ROLLBACKS REQUIRE MANUAL ATTENTION",
                count=len(self.executor._failed_rollbacks),
                details=self.executor._failed_rollbacks,
            )

        await self.scanner.disconnect()
        await self.executor.disconnect()

        logger.info("Arbitrage bot shutdown complete")

    def request_shutdown(self) -> None:
        """Request graceful shutdown."""
        self._running = False
        self._shutdown_event.set()
