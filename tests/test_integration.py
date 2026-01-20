"""Integration tests for the trading bot."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.core.ai_decider import AIDecider, TradingDecision
from bot.core.market_matcher import Market, MarketMatcher
from bot.core.news_fetcher import NewsFetcher, NewsItem
from bot.core.trader import Trader
from bot.main import TradingBot


class TestTradingBotIntegration:
    """Integration tests for TradingBot."""

    @pytest.fixture
    def mock_settings(self) -> MagicMock:
        """Create mock settings."""
        settings = MagicMock()
        settings.simulate = True
        settings.initial_bankroll = 1000.0
        settings.max_position_pct = 0.20
        settings.max_exposure_pct = 0.70
        settings.min_liquidity_usd = 5000.0
        settings.min_confidence = 0.70
        settings.drawdown_pause_pct = 0.40
        settings.kelly_fraction = 1.0
        settings.poll_interval_ms = 100  # Fast for testing
        settings.news_api_key.get_secret_value.return_value = "test-key"
        settings.deepseek_api_key.get_secret_value.return_value = "test-key"
        settings.deepseek_base_url = "https://api.test.com"
        settings.deepseek_model = "test-model"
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
        settings.arb_enabled = False  # Disable for news-focused tests
        settings.arb_min_spread = 0.01
        settings.arb_max_spread = 0.05
        settings.arb_scan_interval_ms = 2000
        settings.arb_min_liquidity = 1000.0
        settings.arb_max_position = 100.0
        settings.arb_slippage = 0.005
        return settings

    @pytest.mark.asyncio
    async def test_full_trading_cycle_simulation(
        self,
        mock_settings: MagicMock,
        sample_news: NewsItem,
        sample_market: Market,
        sample_decision: TradingDecision,
    ) -> None:
        """Test complete trading cycle in simulation mode."""
        bot = TradingBot(mock_settings)

        # Initialize components
        bot.news_fetcher = NewsFetcher(mock_settings)
        bot.market_matcher = MarketMatcher(mock_settings)
        bot.ai_decider = AIDecider(mock_settings)
        bot.trader = Trader(mock_settings)

        # Mock the components
        bot.news_fetcher.fetch_latest = AsyncMock(return_value=[sample_news])
        bot.market_matcher.find_markets = AsyncMock(return_value=[sample_market])
        bot.ai_decider.analyze = AsyncMock(return_value=sample_decision)

        # Connect trader (simulation mode)
        await bot.trader.connect()

        # Run one tick
        await bot._news_tick()

        # Verify trade was executed
        assert len(bot.trader._positions) == 1
        assert sample_market.id in bot.trader._positions

        position = bot.trader._positions[sample_market.id]
        assert position.outcome == "Yes"
        assert position.size_usd > 0

        await bot.trader.disconnect()

    @pytest.mark.asyncio
    async def test_trading_cycle_no_news(
        self,
        mock_settings: MagicMock,
    ) -> None:
        """Test trading cycle with no news."""
        bot = TradingBot(mock_settings)

        bot.news_fetcher = NewsFetcher(mock_settings)
        bot.market_matcher = MarketMatcher(mock_settings)
        bot.ai_decider = AIDecider(mock_settings)
        bot.trader = Trader(mock_settings)

        # No news
        bot.news_fetcher.fetch_latest = AsyncMock(return_value=[])
        bot.market_matcher.find_markets = AsyncMock()
        bot.ai_decider.analyze = AsyncMock()

        await bot.trader.connect()
        await bot._news_tick()

        # No trades should happen
        assert len(bot.trader._positions) == 0
        bot.market_matcher.find_markets.assert_not_called()

        await bot.trader.disconnect()

    @pytest.mark.asyncio
    async def test_trading_cycle_no_matching_markets(
        self,
        mock_settings: MagicMock,
        sample_news: NewsItem,
    ) -> None:
        """Test trading cycle with no matching markets."""
        bot = TradingBot(mock_settings)

        bot.news_fetcher = NewsFetcher(mock_settings)
        bot.market_matcher = MarketMatcher(mock_settings)
        bot.ai_decider = AIDecider(mock_settings)
        bot.trader = Trader(mock_settings)

        bot.news_fetcher.fetch_latest = AsyncMock(return_value=[sample_news])
        bot.market_matcher.find_markets = AsyncMock(return_value=[])
        bot.ai_decider.analyze = AsyncMock()

        await bot.trader.connect()
        await bot._news_tick()

        assert len(bot.trader._positions) == 0
        bot.ai_decider.analyze.assert_not_called()

        await bot.trader.disconnect()

    @pytest.mark.asyncio
    async def test_trading_cycle_pass_decision(
        self,
        mock_settings: MagicMock,
        sample_news: NewsItem,
        sample_market: Market,
        pass_decision: TradingDecision,
    ) -> None:
        """Test trading cycle with pass decision."""
        bot = TradingBot(mock_settings)

        bot.news_fetcher = NewsFetcher(mock_settings)
        bot.market_matcher = MarketMatcher(mock_settings)
        bot.ai_decider = AIDecider(mock_settings)
        bot.trader = Trader(mock_settings)

        bot.news_fetcher.fetch_latest = AsyncMock(return_value=[sample_news])
        bot.market_matcher.find_markets = AsyncMock(return_value=[sample_market])
        bot.ai_decider.analyze = AsyncMock(return_value=pass_decision)

        await bot.trader.connect()
        await bot._news_tick()

        # No trade on pass
        assert len(bot.trader._positions) == 0

        await bot.trader.disconnect()

    @pytest.mark.asyncio
    async def test_trading_cycle_low_confidence(
        self,
        mock_settings: MagicMock,
        sample_news: NewsItem,
        sample_market: Market,
        low_confidence_decision: TradingDecision,
    ) -> None:
        """Test trading cycle with low confidence decision."""
        bot = TradingBot(mock_settings)

        bot.news_fetcher = NewsFetcher(mock_settings)
        bot.market_matcher = MarketMatcher(mock_settings)
        bot.ai_decider = AIDecider(mock_settings)
        bot.trader = Trader(mock_settings)

        bot.news_fetcher.fetch_latest = AsyncMock(return_value=[sample_news])
        bot.market_matcher.find_markets = AsyncMock(return_value=[sample_market])
        bot.ai_decider.analyze = AsyncMock(return_value=low_confidence_decision)

        await bot.trader.connect()
        await bot._news_tick()

        # No trade on low confidence
        assert len(bot.trader._positions) == 0

        await bot.trader.disconnect()

    @pytest.mark.asyncio
    async def test_shutdown_request(
        self,
        mock_settings: MagicMock,
    ) -> None:
        """Test shutdown request stops the bot."""
        bot = TradingBot(mock_settings)
        bot.running = True

        bot.request_shutdown()

        assert not bot.running
        assert bot._shutdown_event.is_set()

    @pytest.mark.asyncio
    async def test_multiple_news_multiple_markets(
        self,
        mock_settings: MagicMock,
    ) -> None:
        """Test handling multiple news items and markets."""
        bot = TradingBot(mock_settings)

        bot.news_fetcher = NewsFetcher(mock_settings)
        bot.market_matcher = MarketMatcher(mock_settings)
        bot.ai_decider = AIDecider(mock_settings)
        bot.trader = Trader(mock_settings)

        # Create multiple news items
        news1 = NewsItem(
            id="n1",
            title="Bitcoin surges",
            description="BTC up",
            source="Test",
            published_at=datetime.now(timezone.utc),
            url="https://example.com/1",
            keywords=["bitcoin"],
        )
        news2 = NewsItem(
            id="n2",
            title="Trump statement",
            description="Political news",
            source="Test",
            published_at=datetime.now(timezone.utc),
            url="https://example.com/2",
            keywords=["trump"],
        )

        market1 = Market(
            id="m1",
            condition_id="c1",
            question="BTC $100k?",
            description="",
            outcomes=["Yes", "No"],
            outcome_tokens=["t1", "t2"],
            liquidity_usd=50000,
            volume_usd=0,
            end_date_iso="2024-12-31T00:00:00Z",
            current_prices={"Yes": 0.40, "No": 0.60},
        )
        market2 = Market(
            id="m2",
            condition_id="c2",
            question="Trump wins?",
            description="",
            outcomes=["Yes", "No"],
            outcome_tokens=["t3", "t4"],
            liquidity_usd=100000,
            volume_usd=0,
            end_date_iso="2024-11-06T00:00:00Z",
            current_prices={"Yes": 0.55, "No": 0.45},
        )

        decision = TradingDecision(
            decision="yes",
            confidence=0.80,
            size_pct=0.10,
            rr_ratio=2.5,
            reason="Test",
        )

        bot.news_fetcher.fetch_latest = AsyncMock(return_value=[news1, news2])

        # Return different markets for different news
        async def mock_find_markets(news: NewsItem) -> list[Market]:
            if "bitcoin" in news.keywords:
                return [market1]
            elif "trump" in news.keywords:
                return [market2]
            return []

        bot.market_matcher.find_markets = mock_find_markets
        bot.ai_decider.analyze = AsyncMock(return_value=decision)

        await bot.trader.connect()
        await bot._news_tick()

        # Should have positions in both markets
        assert len(bot.trader._positions) == 2
        assert "m1" in bot.trader._positions
        assert "m2" in bot.trader._positions

        await bot.trader.disconnect()


class TestEndToEndFlow:
    """End-to-end flow tests."""

    @pytest.mark.asyncio
    async def test_news_to_trade_pipeline(
        self,
        mock_settings: MagicMock,
    ) -> None:
        """Test the complete news-to-trade pipeline."""
        # This tests the actual data flow without external APIs

        # 1. Create realistic news
        news = NewsItem(
            id="real-news-1",
            title="Federal Reserve announces 0.25% rate cut",
            description="The Fed cut rates today amid cooling inflation",
            source="Reuters",
            published_at=datetime.now(timezone.utc),
            url="https://reuters.com/fed-rate-cut",
            keywords=["fed", "interest rate", "inflation"],
        )

        # 2. Create matching market
        market = Market(
            id="fed-rate-market",
            condition_id="fed-cond",
            question="Will the Fed cut rates in January 2024?",
            description="Market on Federal Reserve interest rate decision",
            outcomes=["Yes", "No"],
            outcome_tokens=["fed-yes", "fed-no"],
            liquidity_usd=250000,
            volume_usd=1000000,
            end_date_iso="2024-01-31T00:00:00Z",
            current_prices={"Yes": 0.72, "No": 0.28},
        )

        # 3. Create AI decision
        decision = TradingDecision(
            decision="yes",
            confidence=0.92,
            size_pct=0.18,
            rr_ratio=4.2,
            reason="Fed announced rate cut, market should resolve to Yes",
        )

        # 4. Execute through bot
        bot = TradingBot(mock_settings)
        bot.news_fetcher = NewsFetcher(mock_settings)
        bot.market_matcher = MarketMatcher(mock_settings)
        bot.ai_decider = AIDecider(mock_settings)
        bot.trader = Trader(mock_settings)

        bot.news_fetcher.fetch_latest = AsyncMock(return_value=[news])
        bot.market_matcher.find_markets = AsyncMock(return_value=[market])
        bot.ai_decider.analyze = AsyncMock(return_value=decision)

        await bot.trader.connect()
        await bot._news_tick()

        # Verify trade
        assert "fed-rate-market" in bot.trader._positions
        position = bot.trader._positions["fed-rate-market"]
        assert position.outcome == "Yes"
        assert position.size_usd > 10  # Should be meaningful position (capped by safety limits)

        # Check stats
        stats = bot.trader.get_stats()
        assert stats["positions"] == 1
        assert stats["total_trades"] == 1

        await bot.trader.disconnect()
