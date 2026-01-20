"""Pytest configuration and shared fixtures."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from bot.core.ai_decider import TradingDecision
from bot.core.market_matcher import Market
from bot.core.news_fetcher import NewsItem


@pytest.fixture
def mock_settings() -> MagicMock:
    """Create mock settings for testing."""
    settings = MagicMock()
    settings.simulate = True
    settings.initial_bankroll = 1000.0
    settings.max_position_pct = 0.20
    settings.max_exposure_pct = 0.70
    settings.min_liquidity_usd = 5000.0
    settings.min_confidence = 0.70
    settings.drawdown_pause_pct = 0.40
    settings.kelly_fraction = 1.0
    settings.poll_interval_ms = 500
    settings.redis_url = "redis://localhost:6379/0"
    settings.deepseek_model = "test-model"
    settings.deepseek_base_url = "https://api.test.com"
    settings.news_api_key.get_secret_value.return_value = "test-news-key"
    settings.deepseek_api_key.get_secret_value.return_value = "test-deepseek-key"
    settings.polygon_private_key.get_secret_value.return_value = "0x" + "a" * 64
    # New settings
    settings.max_daily_trades = 20
    settings.max_trades_per_market = 3
    settings.news_check_interval_s = 30
    settings.similarity_threshold = 0.45
    settings.telegram_bot_token = None
    settings.telegram_chat_id = None
    settings.log_level = "INFO"
    settings.min_edge_pct = 0.05
    settings.use_embeddings = False  # Disable for tests
    # Arbitrage settings
    settings.arb_enabled = True
    settings.arb_min_spread = 0.01
    settings.arb_max_spread = 0.05
    settings.arb_scan_interval_ms = 2000
    settings.arb_min_liquidity = 1000.0
    settings.arb_max_position = 100.0
    settings.arb_slippage = 0.005
    return settings


@pytest.fixture
def sample_news() -> NewsItem:
    """Create a sample news item for testing."""
    return NewsItem(
        id="test-news-123",
        title="Trump announces major policy change",
        description="Details about the policy announcement",
        source="Reuters",
        published_at=datetime.now(timezone.utc),
        url="https://example.com/news/trump-policy",
        keywords=["trump", "president"],
    )


@pytest.fixture
def sample_market() -> Market:
    """Create a sample market for testing."""
    return Market(
        id="test-market-456",
        condition_id="cond-789",
        question="Will Trump win the 2024 election?",
        description="Market on the 2024 US presidential election",
        outcomes=["Yes", "No"],
        outcome_tokens=["token-yes-abc", "token-no-def"],
        liquidity_usd=100000.0,
        volume_usd=500000.0,
        end_date_iso="2024-11-06T00:00:00Z",
        current_prices={"Yes": 0.55, "No": 0.45},
        active=True,
    )


@pytest.fixture
def sample_decision() -> TradingDecision:
    """Create a sample trading decision for testing."""
    return TradingDecision(
        decision="yes",
        confidence=0.85,
        size_pct=0.15,
        rr_ratio=3.5,
        reason="Strong news catalyst favoring yes outcome",
    )


@pytest.fixture
def low_confidence_decision() -> TradingDecision:
    """Create a low confidence decision for testing."""
    return TradingDecision(
        decision="yes",
        confidence=0.50,
        size_pct=0.05,
        rr_ratio=1.5,
        reason="Weak signal",
    )


@pytest.fixture
def pass_decision() -> TradingDecision:
    """Create a pass decision for testing."""
    return TradingDecision(
        decision="pass",
        confidence=0.0,
        size_pct=0.0,
        rr_ratio=0.0,
        reason="No clear edge",
    )
