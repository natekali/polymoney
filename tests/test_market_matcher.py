"""Tests for market matching module."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from bot.core.market_matcher import Market, MarketMatcher
from bot.core.news_fetcher import NewsItem


class TestMarket:
    """Tests for Market dataclass."""

    def test_from_gamma_valid(self) -> None:
        """Test parsing valid Gamma API response."""
        data = {
            "id": "test-market-123",
            "conditionId": "condition-456",
            "question": "Will Bitcoin reach $100k?",
            "description": "Market about Bitcoin price",
            "outcomes": "Yes,No",
            "clobTokenIds": "token1,token2",
            "outcomePrices": "0.65,0.35",
            "liquidity": 50000,
            "volume": 100000,
            "endDate": "2024-12-31T23:59:59Z",
            "active": True,
        }
        market = Market.from_gamma(data)

        assert market is not None
        assert market.id == "test-market-123"
        assert market.question == "Will Bitcoin reach $100k?"
        assert market.outcomes == ["Yes", "No"]
        assert market.outcome_tokens == ["token1", "token2"]
        assert market.current_prices == {"Yes": 0.65, "No": 0.35}
        assert market.liquidity_usd == 50000
        assert market.active is True

    def test_from_gamma_missing_optional_fields(self) -> None:
        """Test parsing with missing optional fields."""
        data = {
            "id": "test-123",
            "question": "Test question",
        }
        market = Market.from_gamma(data)

        assert market is not None
        assert market.id == "test-123"
        assert market.liquidity_usd == 0
        assert market.current_prices == {}

    def test_from_gamma_invalid_data(self) -> None:
        """Test handling of invalid data."""
        data = {
            "id": "test",
            "liquidity": "not-a-number",
        }
        # Should handle gracefully
        market = Market.from_gamma(data)
        # Might return None or market with default values depending on implementation

    def test_is_expired_future_date(self) -> None:
        """Test is_expired with future date."""
        future = datetime.now(timezone.utc) + timedelta(days=30)
        market = Market(
            id="test",
            condition_id="cond",
            question="Test?",
            description="",
            outcomes=["Yes", "No"],
            outcome_tokens=[],
            liquidity_usd=1000,
            volume_usd=0,
            end_date_iso=future.isoformat(),
        )
        assert not market.is_expired()

    def test_is_expired_past_date(self) -> None:
        """Test is_expired with past date."""
        past = datetime.now(timezone.utc) - timedelta(days=1)
        market = Market(
            id="test",
            condition_id="cond",
            question="Test?",
            description="",
            outcomes=["Yes", "No"],
            outcome_tokens=[],
            liquidity_usd=1000,
            volume_usd=0,
            end_date_iso=past.isoformat(),
        )
        assert market.is_expired()

    def test_is_expired_no_date(self) -> None:
        """Test is_expired with no end date."""
        market = Market(
            id="test",
            condition_id="cond",
            question="Test?",
            description="",
            outcomes=["Yes", "No"],
            outcome_tokens=[],
            liquidity_usd=1000,
            volume_usd=0,
            end_date_iso="",
        )
        assert not market.is_expired()

    def test_time_until_end_hours(self) -> None:
        """Test time_until_end_hours calculation."""
        future = datetime.now(timezone.utc) + timedelta(hours=24)
        market = Market(
            id="test",
            condition_id="cond",
            question="Test?",
            description="",
            outcomes=["Yes", "No"],
            outcome_tokens=[],
            liquidity_usd=1000,
            volume_usd=0,
            end_date_iso=future.isoformat(),
        )
        hours = market.time_until_end_hours()
        assert 23.5 < hours < 24.5


class TestMarketMatcher:
    """Tests for MarketMatcher class."""

    @pytest.fixture
    def mock_settings(self) -> MagicMock:
        """Create mock settings."""
        settings = MagicMock()
        settings.min_liquidity_usd = 5000
        return settings

    @pytest.fixture
    def sample_news(self) -> NewsItem:
        """Create sample news item."""
        return NewsItem(
            id="news-123",
            title="Trump announces new policy",
            description="Details about the policy",
            source="Reuters",
            published_at=datetime.now(timezone.utc),
            url="https://example.com/news",
            keywords=["trump"],
        )

    @pytest.mark.asyncio
    async def test_connect_creates_session(self, mock_settings: MagicMock) -> None:
        """Test that connect creates session."""
        matcher = MarketMatcher(mock_settings)
        await matcher.connect()
        assert matcher._session is not None
        await matcher.disconnect()

    @pytest.mark.asyncio
    async def test_disconnect_closes_session(self, mock_settings: MagicMock) -> None:
        """Test that disconnect closes session."""
        matcher = MarketMatcher(mock_settings)
        await matcher.connect()
        await matcher.disconnect()
        assert matcher._session is None

    @pytest.mark.asyncio
    async def test_find_markets_requires_connection(
        self, mock_settings: MagicMock, sample_news: NewsItem
    ) -> None:
        """Test find_markets raises if not connected."""
        matcher = MarketMatcher(mock_settings)
        with pytest.raises(RuntimeError, match="not connected"):
            await matcher.find_markets(sample_news)

    def test_texts_match_with_keyword(self, mock_settings: MagicMock) -> None:
        """Test text matching with shared keyword."""
        matcher = MarketMatcher(mock_settings)
        news_text = "trump announces new policy on trade"
        market_text = "will trump win the election"
        keywords = ["trump"]

        assert matcher._texts_match(news_text, market_text, keywords)

    def test_texts_match_no_keyword(self, mock_settings: MagicMock) -> None:
        """Test text matching without shared keyword."""
        matcher = MarketMatcher(mock_settings)
        news_text = "biden announces new policy"
        market_text = "will trump win the election"
        keywords = ["biden"]

        assert not matcher._texts_match(news_text, market_text, keywords)

    def test_texts_match_keyword_only_in_news(self, mock_settings: MagicMock) -> None:
        """Test that keyword must be in both texts."""
        matcher = MarketMatcher(mock_settings)
        news_text = "bitcoin reaches new high"
        market_text = "will ethereum reach $5000"
        keywords = ["bitcoin"]

        assert not matcher._texts_match(news_text, market_text, keywords)
