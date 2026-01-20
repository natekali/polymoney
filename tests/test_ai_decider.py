"""Tests for AI decision maker module."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.core.ai_decider import AIDecider, TradingDecision
from bot.core.market_matcher import Market
from bot.core.news_fetcher import NewsItem


class TestTradingDecision:
    """Tests for TradingDecision dataclass."""

    def test_valid_yes_decision(self) -> None:
        """Test creating valid yes decision."""
        decision = TradingDecision(
            decision="yes",
            confidence=0.85,
            size_pct=0.15,
            rr_ratio=3.5,
            reason="Strong news catalyst",
        )
        assert decision.decision == "yes"
        assert decision.confidence == 0.85

    def test_valid_no_decision(self) -> None:
        """Test creating valid no decision."""
        decision = TradingDecision(
            decision="no",
            confidence=0.75,
            size_pct=0.10,
            rr_ratio=2.5,
            reason="Negative sentiment",
        )
        assert decision.decision == "no"

    def test_pass_decision(self) -> None:
        """Test creating pass decision."""
        decision = TradingDecision(
            decision="pass",
            confidence=0.0,
            size_pct=0.0,
            rr_ratio=0.0,
            reason="Insufficient edge",
        )
        assert decision.decision == "pass"
        assert decision.size_pct == 0.0


class TestAIDecider:
    """Tests for AIDecider class."""

    @pytest.fixture
    def mock_settings(self) -> MagicMock:
        """Create mock settings."""
        settings = MagicMock()
        settings.deepseek_api_key.get_secret_value.return_value = "test-key"
        settings.deepseek_base_url = "https://api.test.com"
        settings.deepseek_model = "test-model"
        return settings

    @pytest.fixture
    def sample_news(self) -> NewsItem:
        """Create sample news item."""
        return NewsItem(
            id="news-123",
            title="Fed raises interest rates by 25 basis points",
            description="The Federal Reserve announced a rate hike",
            source="Reuters",
            published_at=datetime.now(timezone.utc),
            url="https://example.com/fed-news",
            keywords=["fed", "interest rate"],
        )

    @pytest.fixture
    def sample_market(self) -> Market:
        """Create sample market."""
        return Market(
            id="market-456",
            condition_id="cond-789",
            question="Will the Fed raise rates in January?",
            description="Market on Federal Reserve rate decision",
            outcomes=["Yes", "No"],
            outcome_tokens=["token-yes", "token-no"],
            liquidity_usd=50000,
            volume_usd=100000,
            end_date_iso="2024-02-01T00:00:00Z",
            current_prices={"Yes": 0.65, "No": 0.35},
        )

    def test_build_prompt(
        self, mock_settings: MagicMock, sample_news: NewsItem, sample_market: Market
    ) -> None:
        """Test prompt building."""
        decider = AIDecider(mock_settings)
        prompt = decider._build_prompt(sample_news, sample_market)

        assert "Fed raises interest rates" in prompt
        assert "Will the Fed raise rates" in prompt
        assert "Reuters" in prompt
        assert "$50,000" in prompt

    def test_parse_response_valid(self, mock_settings: MagicMock) -> None:
        """Test parsing valid JSON response."""
        decider = AIDecider(mock_settings)
        # Include edge_vs_market > 0.05 to pass validation
        content = '{"decision": "yes", "confidence": 0.85, "size_pct": 0.15, "rr_ratio": 3.5, "reason": "Strong edge", "edge_vs_market": 0.10, "analysis": "Test analysis"}'

        decision = decider._parse_response(content)

        assert decision.decision == "yes"
        assert decision.confidence == 0.85
        assert decision.size_pct == 0.15
        assert decision.rr_ratio == 3.5
        assert "Strong edge" in decision.reason or "edge" in decision.reason.lower()

    def test_parse_response_invalid_json(self, mock_settings: MagicMock) -> None:
        """Test parsing invalid JSON."""
        decider = AIDecider(mock_settings)
        content = "not valid json"

        decision = decider._parse_response(content)

        assert decision.decision == "pass"
        assert "Parse error" in decision.reason

    def test_parse_response_missing_fields(self, mock_settings: MagicMock) -> None:
        """Test parsing JSON with missing fields (defaults to pass due to no edge)."""
        decider = AIDecider(mock_settings)
        content = '{"decision": "yes"}'

        decision = decider._parse_response(content)

        # Without edge_vs_market, it defaults to pass
        assert decision.decision == "pass"
        assert decision.confidence == 0.0

    def test_pass_decision_helper(self, mock_settings: MagicMock) -> None:
        """Test _pass_decision helper."""
        decider = AIDecider(mock_settings)
        decision = decider._pass_decision("Test reason")

        assert decision.decision == "pass"
        assert decision.confidence == 0.0
        assert decision.reason == "Test reason"

    @pytest.mark.asyncio
    async def test_analyze_with_mock_client(
        self,
        mock_settings: MagicMock,
        sample_news: NewsItem,
        sample_market: Market,
    ) -> None:
        """Test analyze with mocked OpenAI client."""
        decider = AIDecider(mock_settings)

        # Mock the OpenAI client with edge_vs_market to pass validation
        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.choices = [
            MagicMock(
                message=MagicMock(
                    content='{"decision": "yes", "confidence": 0.9, "size_pct": 0.2, "rr_ratio": 4.0, "reason": "Clear signal", "edge_vs_market": 0.15, "analysis": "Strong edge"}'
                )
            )
        ]
        mock_client.chat.completions.create = AsyncMock(return_value=mock_response)
        decider._client = mock_client

        decision = await decider.analyze(sample_news, sample_market)

        assert decision.decision == "yes"
        assert decision.confidence == 0.9
        mock_client.chat.completions.create.assert_called_once()

    @pytest.mark.asyncio
    async def test_analyze_handles_empty_response(
        self,
        mock_settings: MagicMock,
        sample_news: NewsItem,
        sample_market: Market,
    ) -> None:
        """Test analyze handles empty response."""
        decider = AIDecider(mock_settings)

        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content=None))]
        mock_client.chat.completions.create = AsyncMock(return_value=mock_response)
        decider._client = mock_client

        decision = await decider.analyze(sample_news, sample_market)

        assert decision.decision == "pass"
        assert "Empty response" in decision.reason

    @pytest.mark.asyncio
    async def test_analyze_handles_exception(
        self,
        mock_settings: MagicMock,
        sample_news: NewsItem,
        sample_market: Market,
    ) -> None:
        """Test analyze handles API exceptions."""
        decider = AIDecider(mock_settings)

        mock_client = AsyncMock()
        mock_client.chat.completions.create = AsyncMock(
            side_effect=Exception("API error")
        )
        decider._client = mock_client

        decision = await decider.analyze(sample_news, sample_market)

        assert decision.decision == "pass"
        assert "Error" in decision.reason
