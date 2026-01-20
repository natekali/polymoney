"""Match news items to Polymarket markets using semantic similarity."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import aiohttp
import structlog
from tenacity import retry, stop_after_attempt, wait_exponential

from bot.utils.embeddings import batch_similarities, compute_similarity

if TYPE_CHECKING:
    from bot.config import Settings
    from bot.core.news_fetcher import NewsItem

logger = structlog.get_logger()

GAMMA_API_URL = "https://gamma-api.polymarket.com"
CLOB_API_URL = "https://clob.polymarket.com"

# Similarity thresholds
DEFAULT_SIMILARITY_THRESHOLD = 0.45  # Minimum similarity to consider a match
HIGH_SIMILARITY_THRESHOLD = 0.65  # High confidence match


@dataclass
class Market:
    """Represents a Polymarket market."""

    id: str
    condition_id: str
    question: str
    description: str
    outcomes: list[str]
    outcome_tokens: list[str]  # Token IDs for each outcome
    liquidity_usd: float
    volume_usd: float
    end_date_iso: str
    current_prices: dict[str, float] = field(default_factory=dict)
    active: bool = True
    category: str = ""
    tags: list[str] = field(default_factory=list)
    resolved_outcome: str | None = None  # Winning outcome after resolution

    @classmethod
    def from_gamma(cls, data: dict[str, Any]) -> Market | None:
        """Create Market from Gamma API response."""
        try:
            # Extract outcomes and tokens
            outcomes = []
            outcome_tokens = []
            prices = {}

            # Gamma returns outcomes in clobTokenIds format - handle multiple formats
            clob_token_ids = data.get("clobTokenIds", "")
            if isinstance(clob_token_ids, list):
                # Already a list - validate tokens are proper strings (not single chars like "[")
                outcome_tokens = [t for t in clob_token_ids if isinstance(t, str) and len(t) > 1]
            elif isinstance(clob_token_ids, str) and clob_token_ids:
                # Try parsing as JSON array first
                if clob_token_ids.startswith("["):
                    import json
                    try:
                        parsed = json.loads(clob_token_ids.replace("'", '"'))
                        if isinstance(parsed, list):
                            outcome_tokens = [str(t) for t in parsed if len(str(t)) > 1]
                    except json.JSONDecodeError:
                        # Fallback to comma-separated
                        outcome_tokens = [t.strip() for t in clob_token_ids.split(",") if len(t.strip()) > 1]
                else:
                    # Comma-separated string
                    outcome_tokens = [t.strip() for t in clob_token_ids.split(",") if len(t.strip()) > 1]

            # Get outcome prices from outcomePrices
            outcome_prices = data.get("outcomePrices", "")
            if isinstance(outcome_prices, str) and outcome_prices:
                # Handle JSON array format: ["0.0055", "0.9945"]
                if outcome_prices.startswith("["):
                    import json

                    try:
                        price_list = json.loads(outcome_prices)
                    except json.JSONDecodeError:
                        # Fallback to comma-separated
                        price_list = [
                            float(p)
                            for p in outcome_prices.replace("[", "")
                            .replace("]", "")
                            .replace('"', "")
                            .split(",")
                        ]
                else:
                    # Handle comma-separated format
                    price_list = [float(p) for p in outcome_prices.split(",")]
            else:
                price_list = []

            # Standard binary market has Yes/No
            outcomes = data.get("outcomes", "Yes,No")
            if isinstance(outcomes, str):
                outcomes = outcomes.split(",")

            for i, outcome in enumerate(outcomes):
                if i < len(price_list):
                    prices[outcome] = price_list[i]

            # Parse end date
            end_date = data.get("endDate", "")
            if not end_date:
                end_date = data.get("endDateIso", "")

            # Extract tags
            tags = data.get("tags", [])
            if isinstance(tags, str):
                tags = [t.strip() for t in tags.split(",") if t.strip()]

            # Check for resolution outcome (Gamma may use different field names)
            resolved_outcome = data.get("winner") or data.get("resolvedOutcome") or data.get("winningOutcome")

            return cls(
                id=data.get("id", ""),
                condition_id=data.get("conditionId", ""),
                question=data.get("question", ""),
                description=data.get("description", ""),
                outcomes=outcomes,
                outcome_tokens=outcome_tokens,
                liquidity_usd=float(data.get("liquidity", 0) or 0),
                volume_usd=float(data.get("volume", 0) or 0),
                end_date_iso=end_date,
                current_prices=prices,
                active=data.get("active", True),
                category=data.get("category", ""),
                tags=tags,
                resolved_outcome=resolved_outcome,
            )
        except (ValueError, KeyError, TypeError) as e:
            logger.warning("Failed to parse market", error=str(e))
            return None

    def is_expired(self) -> bool:
        """Check if market has already ended."""
        if not self.end_date_iso:
            return False
        try:
            end_dt = datetime.fromisoformat(self.end_date_iso.replace("Z", "+00:00"))
            return end_dt < datetime.now(timezone.utc)
        except ValueError:
            return False

    def time_until_end_hours(self) -> float:
        """Get hours until market ends."""
        if not self.end_date_iso:
            return float("inf")
        try:
            end_dt = datetime.fromisoformat(self.end_date_iso.replace("Z", "+00:00"))
            delta = end_dt - datetime.now(timezone.utc)
            return delta.total_seconds() / 3600
        except ValueError:
            return float("inf")

    def edge_potential(self, current_sentiment: float) -> float:
        """Estimate edge potential based on price vs sentiment.

        Args:
            current_sentiment: Estimated probability from 0-1.

        Returns:
            Edge as percentage points (positive = underpriced).
        """
        yes_price = self.current_prices.get("Yes", 0.5)
        return current_sentiment - yes_price


@dataclass
class MatchResult:
    """Result of matching news to a market."""

    market: Market
    similarity_score: float
    match_type: str  # "semantic", "keyword", "exact"
    keywords_matched: list[str] = field(default_factory=list)


class MarketMatcher:
    """Matches news to relevant Polymarket markets using semantic similarity."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._session: aiohttp.ClientSession | None = None
        self._market_cache: dict[str, Market] = {}
        self._market_texts: dict[str, str] = {}  # Pre-computed search texts
        self._cache_time: datetime | None = None
        self._cache_ttl_seconds = 300  # 5 minute cache
        self._similarity_threshold = getattr(
            settings, "similarity_threshold", DEFAULT_SIMILARITY_THRESHOLD
        )

    async def connect(self) -> None:
        """Initialize HTTP session."""
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Accept": "*/*",
            },
        )
        logger.info("MarketMatcher connected")

    async def disconnect(self) -> None:
        """Close HTTP session."""
        if self._session:
            await self._session.close()
            self._session = None
        logger.info("MarketMatcher disconnected")

    async def find_markets(self, news: NewsItem) -> list[Market]:
        """Find markets relevant to the given news item.

        Uses semantic similarity for better matching.

        Args:
            news: The news item to match against.

        Returns:
            List of matching Market objects sorted by relevance.
        """
        if not self._session:
            raise RuntimeError("MarketMatcher not connected")

        # Refresh cache if stale
        await self._ensure_cache()

        # Build news text for matching
        news_text = f"{news.title}. {news.description}"

        # Find matches using multiple strategies
        matches: list[MatchResult] = []

        # Strategy 1: Semantic similarity (batch for efficiency)
        semantic_matches = await self._find_semantic_matches(news_text, news.keywords)
        matches.extend(semantic_matches)

        # Strategy 2: Exact keyword matches (high priority)
        keyword_matches = self._find_keyword_matches(news_text, news.keywords)
        for km in keyword_matches:
            # Don't duplicate if already found semantically
            if not any(m.market.id == km.market.id for m in matches):
                matches.append(km)

        # Sort by similarity score and filter by liquidity
        matches.sort(key=lambda x: x.similarity_score, reverse=True)

        # Return top matches (limit to avoid over-trading)
        top_markets = []
        for match in matches[:10]:  # Max 10 markets per news item
            if match.market.liquidity_usd >= self.settings.min_liquidity_usd:
                top_markets.append(match.market)

        if top_markets:
            logger.info(
                "Found matching markets",
                news_title=news.title[:50],
                market_count=len(top_markets),
                top_similarity=matches[0].similarity_score if matches else 0,
            )

        return top_markets

    async def _find_semantic_matches(
        self, news_text: str, keywords: list[str]
    ) -> list[MatchResult]:
        """Find markets using semantic similarity."""
        matches = []

        # Get max market hours from settings (default 72 hours = 3 days)
        max_hours = getattr(self.settings, "max_market_hours", 72.0)
        short_term_boost = getattr(self.settings, "short_term_boost", 0.15)

        # Get valid markets - filter by active, not expired, AND within time limit
        valid_markets = []
        for m in self._market_cache.values():
            if not m.active or m.is_expired():
                continue
            hours_remaining = m.time_until_end_hours()
            # Skip markets that take too long to resolve (capital locked up)
            if hours_remaining > max_hours:
                continue
            valid_markets.append(m)

        if not valid_markets:
            return matches

        # Get market texts
        market_texts = [self._market_texts.get(m.id, m.question) for m in valid_markets]

        # Batch compute similarities
        similarities = batch_similarities(news_text, market_texts)

        # Filter by threshold
        for market, similarity in zip(valid_markets, similarities):
            if similarity >= self._similarity_threshold:
                # Boost score if keywords match
                keyword_boost = 0.0
                matched_kw = []
                market_text = f"{market.question} {market.description}".lower()
                for kw in keywords:
                    if kw.lower() in market_text:
                        keyword_boost += 0.05
                        matched_kw.append(kw)

                # Boost score for short-term markets (faster capital rotation)
                # Markets resolving sooner get higher boost
                hours_remaining = market.time_until_end_hours()
                if hours_remaining < max_hours and max_hours > 0:
                    # Linear boost: 0 hours = full boost, max_hours = no boost
                    time_boost = (1 - hours_remaining / max_hours) * short_term_boost
                else:
                    time_boost = 0.0

                matches.append(
                    MatchResult(
                        market=market,
                        similarity_score=min(similarity + keyword_boost + time_boost, 1.0),
                        match_type="semantic",
                        keywords_matched=matched_kw,
                    )
                )

        return matches

    def _find_keyword_matches(self, news_text: str, keywords: list[str]) -> list[MatchResult]:
        """Find markets with exact keyword matches."""
        matches = []
        news_lower = news_text.lower()

        # Get max market hours from settings (default 72 hours = 3 days)
        max_hours = getattr(self.settings, "max_market_hours", 72.0)
        short_term_boost = getattr(self.settings, "short_term_boost", 0.15)

        for market in self._market_cache.values():
            if not market.active or market.is_expired():
                continue

            # Skip markets that take too long to resolve
            hours_remaining = market.time_until_end_hours()
            if hours_remaining > max_hours:
                continue

            market_text = f"{market.question} {market.description}".lower()
            matched_keywords = []

            for kw in keywords:
                kw_lower = kw.lower()
                if kw_lower in news_lower and kw_lower in market_text:
                    matched_keywords.append(kw)

            if matched_keywords:
                # Score based on number of keyword matches
                base_score = min(0.5 + len(matched_keywords) * 0.1, 0.9)

                # Boost score for short-term markets
                if hours_remaining < max_hours and max_hours > 0:
                    time_boost = (1 - hours_remaining / max_hours) * short_term_boost
                else:
                    time_boost = 0.0

                matches.append(
                    MatchResult(
                        market=market,
                        similarity_score=min(base_score + time_boost, 1.0),
                        match_type="keyword",
                        keywords_matched=matched_keywords,
                    )
                )

        return matches

    def _texts_match(self, news_text: str, market_text: str, keywords: list[str]) -> bool:
        """Check if news and market texts are related (legacy method)."""
        # At least one keyword must appear in both
        for keyword in keywords:
            if keyword in news_text and keyword in market_text:
                return True
        return False

    async def _ensure_cache(self) -> None:
        """Refresh market cache if stale."""
        now = datetime.now(timezone.utc)

        if self._cache_time:
            age = (now - self._cache_time).total_seconds()
            if age < self._cache_ttl_seconds:
                return

        await self._refresh_cache()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        reraise=True,
    )
    async def _refresh_cache(self) -> None:
        """Fetch all active markets from Gamma API."""
        if not self._session:
            raise RuntimeError("MarketMatcher not connected")

        logger.debug("Refreshing market cache")

        # Fetch active markets
        url = f"{GAMMA_API_URL}/markets"
        params = {
            "active": "true",
            "closed": "false",
            "limit": 500,
        }

        async with self._session.get(url, params=params) as resp:
            if resp.status != 200:
                logger.warning("Gamma API error", status=resp.status)
                return

            data = await resp.json()

        # Parse markets
        self._market_cache.clear()
        self._market_texts.clear()

        for item in data:
            market = Market.from_gamma(item)
            if market and market.id:
                self._market_cache[market.id] = market
                # Pre-compute searchable text
                self._market_texts[market.id] = (
                    f"{market.question}. {market.description}. Tags: {', '.join(market.tags)}"
                )

        self._cache_time = datetime.now(timezone.utc)
        logger.info("Market cache refreshed", market_count=len(self._market_cache))

    def get_cached_market(self, market_id: str) -> Market | None:
        """Get a market from cache only (no API call)."""
        return self._market_cache.get(market_id)

    async def fetch_market(self, market_id: str) -> Market | None:
        """Fetch a specific market from API (bypasses cache)."""
        if not self._session:
            raise RuntimeError("MarketMatcher not connected")

        url = f"{GAMMA_API_URL}/markets/{market_id}"
        async with self._session.get(url) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            market = Market.from_gamma(data)
            if market:
                # Update cache with fresh data
                self._market_cache[market_id] = market
            return market

    async def get_market_by_id(self, market_id: str) -> Market | None:
        """Fetch a specific market by ID (checks cache first)."""
        if not self._session:
            raise RuntimeError("MarketMatcher not connected")

        # Check cache first
        if market_id in self._market_cache:
            return self._market_cache[market_id]

        # Fetch from API
        return await self.fetch_market(market_id)

    async def get_hot_markets(self, min_volume: float = 10000) -> list[Market]:
        """Get markets with high recent volume (potential opportunities)."""
        await self._ensure_cache()

        hot = [
            m
            for m in self._market_cache.values()
            if m.active and not m.is_expired() and m.volume_usd >= min_volume
        ]
        hot.sort(key=lambda x: x.volume_usd, reverse=True)
        return hot[:20]
