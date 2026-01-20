"""News fetching from multiple sources with automatic rotation.

Supports:
- NewsAPI.org (100 req/day free)
- GNews.io (100 req/day free)
- NewsData.io (200 credits/day free)
- Currents API (600 req/day free)
- TheNewsAPI (100 req/day free)
- MediaStack (500 req/month free)
- WorldNewsAPI (100 req/day free)

Automatically rotates between sources when rate limited.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import aiohttp
import structlog
from tenacity import retry, stop_after_attempt, wait_exponential

if TYPE_CHECKING:
    from bot.config import Settings

logger = structlog.get_logger()

# API endpoints
NEWSAPI_BASE_URL = "https://newsapi.org/v2"
GNEWS_BASE_URL = "https://gnews.io/api/v4"
NEWSDATA_BASE_URL = "https://newsdata.io/api/1"
CURRENTS_BASE_URL = "https://api.currentsapi.services/v1"
THENEWSAPI_BASE_URL = "https://api.thenewsapi.com/v1"
MEDIASTACK_BASE_URL = "http://api.mediastack.com/v1"
WORLDNEWSAPI_BASE_URL = "https://api.worldnewsapi.com"

# News source configuration - order determines priority
NEWS_SOURCES = ["newsapi", "gnews", "newsdata", "currents", "thenewsapi", "mediastack", "worldnewsapi"]

# API rate limit cooldown periods (in seconds)
API_COOLDOWNS = {
    "newsapi": 3600,      # 1 hour for NewsAPI free tier
    "gnews": 3600,        # 1 hour for GNews free tier
    "newsdata": 3600,     # 1 hour for NewsData free tier
    "currents": 600,      # 10 min - they have 600/day so more lenient
    "thenewsapi": 3600,   # 1 hour
    "mediastack": 7200,   # 2 hours - limited monthly quota
    "worldnewsapi": 3600, # 1 hour
    "default": 60,        # 1 minute default
}


@dataclass
class NewsItem:
    """Represents a news article."""

    id: str
    title: str
    description: str
    source: str
    published_at: datetime
    url: str
    keywords: list[str] = field(default_factory=list)

    @classmethod
    def from_newsapi(cls, article: dict[str, Any]) -> NewsItem | None:
        """Create NewsItem from NewsAPI article response."""
        title = article.get("title")
        if not title or title == "[Removed]":
            return None

        url = article.get("url", "")
        article_id = hashlib.sha256(url.encode()).hexdigest()[:16]

        published_str = article.get("publishedAt", "")
        try:
            published_at = datetime.fromisoformat(published_str.replace("Z", "+00:00"))
        except ValueError:
            published_at = datetime.now(timezone.utc)

        keywords = _extract_keywords(title)

        return cls(
            id=article_id,
            title=title,
            description=article.get("description") or "",
            source=article.get("source", {}).get("name", "Unknown"),
            published_at=published_at,
            url=url,
            keywords=keywords,
        )

    @classmethod
    def from_gnews(cls, article: dict[str, Any]) -> NewsItem | None:
        """Create NewsItem from GNews article response."""
        title = article.get("title")
        if not title:
            return None

        url = article.get("url", "")
        article_id = hashlib.sha256(url.encode()).hexdigest()[:16]

        published_str = article.get("publishedAt", "")
        try:
            published_at = datetime.fromisoformat(published_str.replace("Z", "+00:00"))
        except ValueError:
            published_at = datetime.now(timezone.utc)

        keywords = _extract_keywords(title)

        return cls(
            id=article_id,
            title=title,
            description=article.get("description") or "",
            source=article.get("source", {}).get("name", "Unknown"),
            published_at=published_at,
            url=url,
            keywords=keywords,
        )

    @classmethod
    def from_newsdata(cls, article: dict[str, Any]) -> NewsItem | None:
        """Create NewsItem from NewsData article response."""
        title = article.get("title")
        if not title:
            return None

        url = article.get("link", "")
        article_id = article.get("article_id") or hashlib.sha256(url.encode()).hexdigest()[:16]

        published_str = article.get("pubDate", "")
        try:
            # NewsData format: "2024-01-15 10:30:00"
            published_at = datetime.strptime(published_str, "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            published_at = datetime.now(timezone.utc)

        keywords = _extract_keywords(title)

        return cls(
            id=str(article_id),
            title=title,
            description=article.get("description") or "",
            source=article.get("source_id", "Unknown"),
            published_at=published_at,
            url=url,
            keywords=keywords,
        )

    @classmethod
    def from_currents(cls, article: dict[str, Any]) -> NewsItem | None:
        """Create NewsItem from Currents API article response."""
        title = article.get("title")
        if not title:
            return None

        url = article.get("url", "")
        article_id = article.get("id") or hashlib.sha256(url.encode()).hexdigest()[:16]

        published_str = article.get("published", "")
        try:
            published_at = datetime.fromisoformat(published_str.replace("Z", "+00:00"))
        except ValueError:
            published_at = datetime.now(timezone.utc)

        keywords = _extract_keywords(title)

        return cls(
            id=str(article_id),
            title=title,
            description=article.get("description") or "",
            source=article.get("author", "Currents"),
            published_at=published_at,
            url=url,
            keywords=keywords,
        )

    @classmethod
    def from_thenewsapi(cls, article: dict[str, Any]) -> NewsItem | None:
        """Create NewsItem from TheNewsAPI article response."""
        title = article.get("title")
        if not title:
            return None

        url = article.get("url", "")
        article_id = article.get("uuid") or hashlib.sha256(url.encode()).hexdigest()[:16]

        published_str = article.get("published_at", "")
        try:
            published_at = datetime.fromisoformat(published_str.replace("Z", "+00:00"))
        except ValueError:
            published_at = datetime.now(timezone.utc)

        keywords = _extract_keywords(title)

        return cls(
            id=str(article_id),
            title=title,
            description=article.get("description") or article.get("snippet") or "",
            source=article.get("source", "TheNewsAPI"),
            published_at=published_at,
            url=url,
            keywords=keywords,
        )

    @classmethod
    def from_mediastack(cls, article: dict[str, Any]) -> NewsItem | None:
        """Create NewsItem from MediaStack article response."""
        title = article.get("title")
        if not title:
            return None

        url = article.get("url", "")
        article_id = hashlib.sha256(url.encode()).hexdigest()[:16]

        published_str = article.get("published_at", "")
        try:
            published_at = datetime.fromisoformat(published_str.replace("Z", "+00:00"))
        except ValueError:
            published_at = datetime.now(timezone.utc)

        keywords = _extract_keywords(title)

        return cls(
            id=str(article_id),
            title=title,
            description=article.get("description") or "",
            source=article.get("source", "MediaStack"),
            published_at=published_at,
            url=url,
            keywords=keywords,
        )

    @classmethod
    def from_worldnewsapi(cls, article: dict[str, Any]) -> NewsItem | None:
        """Create NewsItem from WorldNewsAPI article response."""
        title = article.get("title")
        if not title:
            return None

        url = article.get("url", "")
        article_id = str(article.get("id", "")) or hashlib.sha256(url.encode()).hexdigest()[:16]

        published_str = article.get("publish_date", "")
        try:
            published_at = datetime.fromisoformat(published_str.replace("Z", "+00:00"))
        except ValueError:
            published_at = datetime.now(timezone.utc)

        keywords = _extract_keywords(title)

        return cls(
            id=str(article_id),
            title=title,
            description=article.get("text", "")[:500] if article.get("text") else "",
            source=article.get("source_country", "WorldNews"),
            published_at=published_at,
            url=url,
            keywords=keywords,
        )


def _extract_keywords(text: str) -> list[str]:
    """Extract potential market-relevant keywords from text."""
    market_terms = {
        "trump", "biden", "election", "fed", "federal reserve", "interest rate",
        "bitcoin", "crypto", "ethereum", "sec", "congress", "senate", "house",
        "supreme court", "president", "china", "russia", "ukraine", "israel",
        "gaza", "nato", "inflation", "recession", "gdp", "jobs", "unemployment",
        "indictment", "trial", "verdict", "ai", "openai", "google", "apple",
        "microsoft", "tesla", "elon musk", "spacex", "war", "peace", "treaty",
    }

    text_lower = text.lower()
    found = []
    for term in market_terms:
        if term in text_lower:
            found.append(term)
    return found


class NewsFetcher:
    """Fetches news from multiple sources with automatic rotation."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._session: aiohttp.ClientSession | None = None
        self._notifications: Any = None
        self._seen_ids: set[str] = set()
        self._rate_limited_until: dict[str, datetime] = {}
        self._standby_notified: dict[str, bool] = {}
        self._current_source_index = 0
        self._fetch_counts: dict[str, int] = {src: 0 for src in NEWS_SOURCES}

    def set_notifications(self, notifications: Any) -> None:
        """Set notification manager."""
        self._notifications = notifications

    def _get_available_sources(self) -> list[str]:
        """Get list of sources that are not rate-limited."""
        available = []
        for source in NEWS_SOURCES:
            if not self.is_in_standby(source):
                # Check if API key is configured
                if source == "newsapi" and self.settings.news_api_key:
                    available.append(source)
                elif source == "gnews" and self.settings.gnews_api_key:
                    available.append(source)
                elif source == "newsdata" and self.settings.newsdata_api_key:
                    available.append(source)
                elif source == "currents" and self.settings.currents_api_key:
                    available.append(source)
                elif source == "thenewsapi" and self.settings.thenewsapi_key:
                    available.append(source)
                elif source == "mediastack" and self.settings.mediastack_api_key:
                    available.append(source)
                elif source == "worldnewsapi" and self.settings.worldnewsapi_key:
                    available.append(source)
        return available

    def is_in_standby(self, api_name: str) -> bool:
        """Check if API is in standby mode due to rate limiting."""
        if api_name not in self._rate_limited_until:
            return False
        return datetime.now(timezone.utc) < self._rate_limited_until[api_name]

    def get_standby_remaining(self, api_name: str) -> int:
        """Get remaining standby time in seconds."""
        if api_name not in self._rate_limited_until:
            return 0
        remaining = (self._rate_limited_until[api_name] - datetime.now(timezone.utc)).total_seconds()
        return max(0, int(remaining))

    def enter_standby(self, api_name: str) -> None:
        """Enter standby mode for an API after rate limit."""
        cooldown = API_COOLDOWNS.get(api_name, API_COOLDOWNS["default"])
        self._rate_limited_until[api_name] = datetime.now(timezone.utc) + timedelta(seconds=cooldown)
        logger.info(
            f"Entering standby mode for {api_name}",
            cooldown_minutes=cooldown // 60,
            resume_at=self._rate_limited_until[api_name].isoformat(),
        )

    def exit_standby(self, api_name: str) -> None:
        """Exit standby mode for an API."""
        if api_name in self._rate_limited_until:
            del self._rate_limited_until[api_name]
            self._standby_notified[api_name] = False
            logger.info(f"Exited standby mode for {api_name}")

    async def connect(self) -> None:
        """Initialize HTTP session."""
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Accept": "*/*",
            },
        )

        # Log available sources
        available = self._get_available_sources()
        logger.info(
            "NewsFetcher connected",
            available_sources=available,
            total_sources=len(available),
        )

    async def disconnect(self) -> None:
        """Close HTTP session."""
        if self._session:
            await self._session.close()
            self._session = None
        logger.info("NewsFetcher disconnected", fetch_counts=self._fetch_counts)

    async def fetch_latest(self) -> list[NewsItem]:
        """Fetch latest news items with PARALLEL source fetching.

        Fetches from up to 3 sources simultaneously for better coverage
        and resilience against rate limiting.

        Returns:
            List of new NewsItem objects.
        """
        if not self._session:
            raise RuntimeError("NewsFetcher not connected")

        available_sources = self._get_available_sources()

        if not available_sources:
            # All sources rate-limited
            remaining_times = {
                src: self.get_standby_remaining(src) // 60
                for src in NEWS_SOURCES
                if self.is_in_standby(src)
            }
            logger.debug("All news sources in standby", remaining_minutes=remaining_times)
            return []

        # Fetch from up to 3 sources in parallel
        items = await self._fetch_parallel(available_sources[:3])

        # Filter out already-seen items
        new_items = [item for item in items if item.id not in self._seen_ids]

        # Mark as seen
        for item in new_items:
            self._seen_ids.add(item.id)

        if new_items:
            logger.info("Fetched new items", count=len(new_items))

        return new_items

    async def _fetch_parallel(self, sources: list[str]) -> list[NewsItem]:
        """Fetch from multiple sources in parallel.

        Args:
            sources: List of source names to fetch from (max 3)

        Returns:
            Combined list of NewsItem from all successful fetches
        """
        import asyncio

        async def fetch_single(source: str) -> list[NewsItem]:
            """Fetch from a single source with error handling."""
            try:
                items: list[NewsItem] = []
                if source == "newsapi":
                    items = await self._fetch_newsapi()
                elif source == "gnews":
                    items = await self._fetch_gnews()
                elif source == "newsdata":
                    items = await self._fetch_newsdata()
                elif source == "currents":
                    items = await self._fetch_currents()
                elif source == "thenewsapi":
                    items = await self._fetch_thenewsapi()
                elif source == "mediastack":
                    items = await self._fetch_mediastack()
                elif source == "worldnewsapi":
                    items = await self._fetch_worldnewsapi()

                if items:
                    self._fetch_counts[source] += 1
                    self.exit_standby(source)
                    logger.debug(f"Parallel fetch success", source=source, count=len(items))
                return items

            except aiohttp.ClientResponseError as e:
                if e.status == 429:
                    self._handle_rate_limit(source)
                else:
                    logger.warning(f"{source} error: {e.status}")
                return []
            except Exception as e:
                logger.debug(f"{source} fetch failed: {e}")
                return []

        # Run all fetches in parallel
        tasks = [fetch_single(src) for src in sources]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Combine results, filtering out exceptions
        all_items: list[NewsItem] = []
        seen_ids: set[str] = set()

        for result in results:
            if isinstance(result, list):
                for item in result:
                    # Deduplicate across sources
                    if item.id not in seen_ids:
                        seen_ids.add(item.id)
                        all_items.append(item)

        return all_items

    def _handle_rate_limit(self, source: str) -> None:
        """Handle rate limiting for a source."""
        if not self.is_in_standby(source):
            self.enter_standby(source)

            # Check if all sources are now rate-limited
            available = self._get_available_sources()
            if not available:
                # Notify only once when ALL sources are exhausted
                if not all(self._standby_notified.get(src, False) for src in NEWS_SOURCES):
                    self._standby_notified[source] = True
                    # Will notify asynchronously
                    logger.warning("All news sources rate-limited, entering full standby")

    async def _notify_standby(self, api_name: str, minutes: int) -> None:
        """Send a single notification when entering standby mode."""
        if self._notifications:
            try:
                available = self._get_available_sources()
                if available:
                    msg = (
                        f"⏸️ *{api_name.upper()} Rate Limited*\n\n"
                        f"Switching to: {', '.join(available)}\n"
                        f"Bot continues automatically."
                    )
                else:
                    msg = (
                        f"⏸️ *All News Sources Rate Limited*\n\n"
                        f"All free tier limits reached.\n"
                        f"Will resume in ~{minutes} minutes."
                    )
                await self._notifications.send_message(msg)
            except Exception as e:
                logger.debug(f"Failed to send standby notification: {e}")

    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=2, max=5),
        reraise=True,
    )
    async def _fetch_newsapi(self) -> list[NewsItem]:
        """Fetch from NewsAPI."""
        if not self._session:
            raise RuntimeError("NewsFetcher not connected")

        api_key = self.settings.news_api_key.get_secret_value()
        items: list[NewsItem] = []

        # Fetch top headlines
        headlines_url = f"{NEWSAPI_BASE_URL}/top-headlines"
        params = {"apiKey": api_key, "country": "us", "pageSize": 50}

        async with self._session.get(headlines_url, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                for article in data.get("articles", []):
                    item = NewsItem.from_newsapi(article)
                    if item and item.keywords:
                        items.append(item)
            elif resp.status == 429:
                raise aiohttp.ClientResponseError(resp.request_info, resp.history, status=429)

        logger.debug("NewsAPI fetch complete", article_count=len(items), source="newsapi")
        return items

    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=2, max=5),
        reraise=True,
    )
    async def _fetch_gnews(self) -> list[NewsItem]:
        """Fetch from GNews.io."""
        if not self._session:
            raise RuntimeError("NewsFetcher not connected")

        if not self.settings.gnews_api_key:
            return []

        api_key = self.settings.gnews_api_key.get_secret_value()
        items: list[NewsItem] = []

        # Fetch top headlines
        url = f"{GNEWS_BASE_URL}/top-headlines"
        params = {
            "apikey": api_key,
            "lang": "en",
            "country": "us",
            "max": 10,  # Free tier limit
        }

        async with self._session.get(url, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                for article in data.get("articles", []):
                    item = NewsItem.from_gnews(article)
                    if item and item.keywords:
                        items.append(item)
            elif resp.status == 429 or resp.status == 403:
                # GNews returns 403 for rate limit exceeded
                raise aiohttp.ClientResponseError(resp.request_info, resp.history, status=429)
            elif resp.status != 200:
                logger.debug(f"GNews returned status {resp.status}")

        # Also search for market-relevant terms
        search_url = f"{GNEWS_BASE_URL}/search"
        search_terms = ["bitcoin", "trump", "election", "federal reserve"]

        for term in search_terms[:2]:  # Limit searches to conserve quota
            params = {
                "apikey": api_key,
                "q": term,
                "lang": "en",
                "max": 5,
            }

            try:
                async with self._session.get(search_url, params=params) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        for article in data.get("articles", []):
                            item = NewsItem.from_gnews(article)
                            if item and item.keywords:
                                if not any(existing.id == item.id for existing in items):
                                    items.append(item)
                    elif resp.status == 429 or resp.status == 403:
                        break  # Stop searching, quota exhausted
            except Exception:
                break

        logger.debug("GNews fetch complete", article_count=len(items), source="gnews")
        return items

    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=2, max=5),
        reraise=True,
    )
    async def _fetch_newsdata(self) -> list[NewsItem]:
        """Fetch from NewsData.io."""
        if not self._session:
            raise RuntimeError("NewsFetcher not connected")

        if not self.settings.newsdata_api_key:
            return []

        api_key = self.settings.newsdata_api_key.get_secret_value()
        items: list[NewsItem] = []

        # Fetch latest news
        url = f"{NEWSDATA_BASE_URL}/latest"
        params = {
            "apikey": api_key,
            "language": "en",
            "country": "us",
        }

        async with self._session.get(url, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                if data.get("status") == "success":
                    for article in data.get("results", []):
                        item = NewsItem.from_newsdata(article)
                        if item and item.keywords:
                            items.append(item)
                elif data.get("status") == "error":
                    # Check for rate limit error
                    if "rate limit" in str(data.get("results", {})).lower():
                        raise aiohttp.ClientResponseError(
                            resp.request_info, resp.history, status=429
                        )
            elif resp.status == 429:
                raise aiohttp.ClientResponseError(resp.request_info, resp.history, status=429)
            elif resp.status == 401:
                logger.warning("NewsData API key invalid or expired")

        # Search for specific topics
        search_terms = ["crypto", "politics", "economy"]

        for term in search_terms[:2]:
            params = {
                "apikey": api_key,
                "q": term,
                "language": "en",
            }

            try:
                async with self._session.get(url, params=params) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        if data.get("status") == "success":
                            for article in data.get("results", []):
                                item = NewsItem.from_newsdata(article)
                                if item and item.keywords:
                                    if not any(existing.id == item.id for existing in items):
                                        items.append(item)
                    elif resp.status == 429:
                        break
            except Exception:
                break

        logger.debug("NewsData fetch complete", article_count=len(items), source="newsdata")
        return items

    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=2, max=5),
        reraise=True,
    )
    async def _fetch_currents(self) -> list[NewsItem]:
        """Fetch from Currents API (currentsapi.services)."""
        if not self._session:
            raise RuntimeError("NewsFetcher not connected")

        if not self.settings.currents_api_key:
            return []

        api_key = self.settings.currents_api_key.get_secret_value()
        items: list[NewsItem] = []

        # Fetch latest news
        url = f"{CURRENTS_BASE_URL}/latest-news"
        params = {
            "apiKey": api_key,
            "language": "en",
            "country": "us",
        }

        async with self._session.get(url, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                if data.get("status") == "ok":
                    for article in data.get("news", []):
                        item = NewsItem.from_currents(article)
                        if item and item.keywords:
                            items.append(item)
            elif resp.status == 429:
                raise aiohttp.ClientResponseError(resp.request_info, resp.history, status=429)

        logger.debug("Currents fetch complete", article_count=len(items), source="currents")
        return items

    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=2, max=5),
        reraise=True,
    )
    async def _fetch_thenewsapi(self) -> list[NewsItem]:
        """Fetch from TheNewsAPI (thenewsapi.com)."""
        if not self._session:
            raise RuntimeError("NewsFetcher not connected")

        if not self.settings.thenewsapi_key:
            return []

        api_key = self.settings.thenewsapi_key.get_secret_value()
        items: list[NewsItem] = []

        # Fetch top stories
        url = f"{THENEWSAPI_BASE_URL}/news/top"
        params = {
            "api_token": api_key,
            "language": "en",
            "locale": "us",
        }

        async with self._session.get(url, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                for article in data.get("data", []):
                    item = NewsItem.from_thenewsapi(article)
                    if item and item.keywords:
                        items.append(item)
            elif resp.status == 429:
                raise aiohttp.ClientResponseError(resp.request_info, resp.history, status=429)

        logger.debug("TheNewsAPI fetch complete", article_count=len(items), source="thenewsapi")
        return items

    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=2, max=5),
        reraise=True,
    )
    async def _fetch_mediastack(self) -> list[NewsItem]:
        """Fetch from MediaStack API."""
        if not self._session:
            raise RuntimeError("NewsFetcher not connected")

        if not self.settings.mediastack_api_key:
            return []

        api_key = self.settings.mediastack_api_key.get_secret_value()
        items: list[NewsItem] = []

        # Fetch live news (note: http only for free tier)
        url = f"{MEDIASTACK_BASE_URL}/news"
        params = {
            "access_key": api_key,
            "languages": "en",
            "countries": "us",
            "limit": 50,
        }

        async with self._session.get(url, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                for article in data.get("data", []):
                    item = NewsItem.from_mediastack(article)
                    if item and item.keywords:
                        items.append(item)
            elif resp.status == 429:
                raise aiohttp.ClientResponseError(resp.request_info, resp.history, status=429)

        logger.debug("MediaStack fetch complete", article_count=len(items), source="mediastack")
        return items

    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=2, max=5),
        reraise=True,
    )
    async def _fetch_worldnewsapi(self) -> list[NewsItem]:
        """Fetch from WorldNewsAPI."""
        if not self._session:
            raise RuntimeError("NewsFetcher not connected")

        if not self.settings.worldnewsapi_key:
            return []

        api_key = self.settings.worldnewsapi_key.get_secret_value()
        items: list[NewsItem] = []

        # Fetch top news
        url = f"{WORLDNEWSAPI_BASE_URL}/top-news"
        params = {
            "api-key": api_key,
            "source-country": "us",
            "language": "en",
        }

        async with self._session.get(url, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                top_news = data.get("top_news", [])
                # WorldNewsAPI returns nested structure
                for category in top_news:
                    for article in category.get("news", []):
                        item = NewsItem.from_worldnewsapi(article)
                        if item and item.keywords:
                            items.append(item)
            elif resp.status == 429:
                raise aiohttp.ClientResponseError(resp.request_info, resp.history, status=429)

        logger.debug("WorldNewsAPI fetch complete", article_count=len(items), source="worldnewsapi")
        return items

    async def _notify_error(self, error: str, context: str) -> None:
        """Send error notification if notification manager is set."""
        if self._notifications:
            try:
                await self._notifications.notify_error(error, context)
            except Exception as e:
                logger.warning("Failed to send error notification", error=str(e))
