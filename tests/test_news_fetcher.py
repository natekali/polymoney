"""Tests for news fetching module."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.core.news_fetcher import NewsItem, NewsFetcher, _extract_keywords


class TestExtractKeywords:
    """Tests for keyword extraction."""

    def test_extracts_political_keywords(self) -> None:
        """Test extraction of political keywords."""
        text = "Trump announces new policy on China trade"
        keywords = _extract_keywords(text)
        assert "trump" in keywords
        assert "china" in keywords

    def test_extracts_crypto_keywords(self) -> None:
        """Test extraction of crypto keywords."""
        text = "Bitcoin reaches new high as Ethereum follows"
        keywords = _extract_keywords(text)
        assert "bitcoin" in keywords
        assert "ethereum" in keywords

    def test_extracts_financial_keywords(self) -> None:
        """Test extraction of financial keywords."""
        text = "Fed raises interest rate amid inflation concerns"
        keywords = _extract_keywords(text)
        assert "fed" in keywords
        assert "interest rate" in keywords
        assert "inflation" in keywords

    def test_case_insensitive(self) -> None:
        """Test case insensitivity."""
        text = "BIDEN announces CONGRESS meeting"
        keywords = _extract_keywords(text)
        assert "biden" in keywords
        assert "congress" in keywords

    def test_no_keywords(self) -> None:
        """Test text with no relevant keywords."""
        text = "Local sports team wins championship"
        keywords = _extract_keywords(text)
        assert keywords == []


class TestNewsItem:
    """Tests for NewsItem dataclass."""

    def test_from_newsapi_valid_article(self) -> None:
        """Test parsing valid NewsAPI article."""
        article = {
            "title": "Trump announces new policy",
            "description": "Details of the policy",
            "url": "https://example.com/article",
            "publishedAt": "2024-01-15T10:30:00Z",
            "source": {"name": "Reuters"},
        }
        item = NewsItem.from_newsapi(article)

        assert item is not None
        assert item.title == "Trump announces new policy"
        assert item.description == "Details of the policy"
        assert item.source == "Reuters"
        assert "trump" in item.keywords
        assert len(item.id) == 16  # SHA256 hash prefix

    def test_from_newsapi_removed_article(self) -> None:
        """Test handling of removed articles."""
        article = {
            "title": "[Removed]",
            "url": "https://example.com/removed",
        }
        item = NewsItem.from_newsapi(article)
        assert item is None

    def test_from_newsapi_missing_title(self) -> None:
        """Test handling of missing title."""
        article = {
            "url": "https://example.com/notitle",
            "description": "Some description",
        }
        item = NewsItem.from_newsapi(article)
        assert item is None

    def test_from_newsapi_invalid_date(self) -> None:
        """Test handling of invalid date."""
        article = {
            "title": "Bitcoin news",
            "url": "https://example.com/btc",
            "publishedAt": "invalid-date",
        }
        item = NewsItem.from_newsapi(article)
        assert item is not None
        assert item.published_at is not None

    def test_from_newsapi_empty_description(self) -> None:
        """Test handling of missing description."""
        article = {
            "title": "Bitcoin surges",
            "url": "https://example.com/btc",
            "publishedAt": "2024-01-15T10:30:00Z",
            "source": {"name": "Bloomberg"},
        }
        item = NewsItem.from_newsapi(article)
        assert item is not None
        assert item.description == ""


class TestNewsFetcher:
    """Tests for NewsFetcher class."""

    @pytest.fixture
    def mock_settings(self) -> MagicMock:
        """Create mock settings."""
        settings = MagicMock()
        settings.news_api_key.get_secret_value.return_value = "test-api-key"
        return settings

    @pytest.mark.asyncio
    async def test_connect_creates_session(self, mock_settings: MagicMock) -> None:
        """Test that connect creates an aiohttp session."""
        fetcher = NewsFetcher(mock_settings)
        await fetcher.connect()

        assert fetcher._session is not None
        await fetcher.disconnect()

    @pytest.mark.asyncio
    async def test_disconnect_closes_session(self, mock_settings: MagicMock) -> None:
        """Test that disconnect closes the session."""
        fetcher = NewsFetcher(mock_settings)
        await fetcher.connect()
        await fetcher.disconnect()

        assert fetcher._session is None

    @pytest.mark.asyncio
    async def test_fetch_latest_requires_connection(self, mock_settings: MagicMock) -> None:
        """Test that fetch_latest raises if not connected."""
        fetcher = NewsFetcher(mock_settings)

        with pytest.raises(RuntimeError, match="not connected"):
            await fetcher.fetch_latest()

    @pytest.mark.asyncio
    async def test_deduplication(self, mock_settings: MagicMock) -> None:
        """Test that duplicate news items are filtered."""
        fetcher = NewsFetcher(mock_settings)
        await fetcher.connect()

        # Mock the API response
        mock_response = {
            "articles": [
                {
                    "title": "Bitcoin news",
                    "url": "https://example.com/btc1",
                    "publishedAt": "2024-01-15T10:30:00Z",
                    "source": {"name": "Test"},
                }
            ]
        }

        with patch.object(fetcher._session, "get") as mock_get:
            mock_resp = AsyncMock()
            mock_resp.status = 200
            mock_resp.json = AsyncMock(return_value=mock_response)
            mock_get.return_value.__aenter__.return_value = mock_resp

            # First fetch should return the item
            items1 = await fetcher.fetch_latest()

            # Second fetch should dedupe
            items2 = await fetcher.fetch_latest()

        # Check item was seen and deduped
        assert len(items1) == 1
        assert len(items2) == 0

        await fetcher.disconnect()
