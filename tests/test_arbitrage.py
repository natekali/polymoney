"""Tests for the arbitrage module."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.core.arbitrage import (
    ArbitrageOpportunity,
    ArbitragePosition,
    ArbitrageResult,
    ArbitrageScanner,
    ArbitrageExecutor,
    ArbitrageBot,
)


class TestArbitrageOpportunity:
    """Tests for ArbitrageOpportunity dataclass."""

    def test_profit_cents(self) -> None:
        """Test profit calculation in cents."""
        opp = ArbitrageOpportunity(
            market_id="test-123",
            condition_id="cond-456",
            question="Will BTC be above $100k?",
            yes_price=0.48,
            no_price=0.50,
            combined_price=0.98,
            spread=0.02,  # 2 cents
            yes_token_id="yes-token",
            no_token_id="no-token",
            liquidity_usd=10000.0,
            end_time=datetime.now(timezone.utc) + timedelta(minutes=15),
        )

        assert opp.profit_cents == pytest.approx(2.0)
        assert opp.profit_pct == 2.0

    def test_is_valid_not_expired(self) -> None:
        """Test opportunity validity check for non-expired market."""
        opp = ArbitrageOpportunity(
            market_id="test-123",
            condition_id="cond-456",
            question="Test market",
            yes_price=0.48,
            no_price=0.50,
            combined_price=0.98,
            spread=0.02,
            yes_token_id="yes",
            no_token_id="no",
            liquidity_usd=10000.0,
            end_time=datetime.now(timezone.utc) + timedelta(minutes=10),
        )

        assert opp.is_valid is True

    def test_is_valid_expired(self) -> None:
        """Test opportunity validity check for expired market."""
        opp = ArbitrageOpportunity(
            market_id="test-123",
            condition_id="cond-456",
            question="Test market",
            yes_price=0.48,
            no_price=0.50,
            combined_price=0.98,
            spread=0.02,
            yes_token_id="yes",
            no_token_id="no",
            liquidity_usd=10000.0,
            end_time=datetime.now(timezone.utc) - timedelta(minutes=5),
        )

        assert opp.is_valid is False


class TestArbitragePosition:
    """Tests for ArbitragePosition dataclass."""

    def test_guaranteed_return(self) -> None:
        """Test guaranteed return calculation."""
        position = ArbitragePosition(
            market_id="test-123",
            condition_id="cond-456",
            question="Test market",
            yes_order_id="order-yes",
            no_order_id="order-no",
            yes_size=100.0,  # 100 shares
            no_size=100.0,
            yes_price=0.48,
            no_price=0.50,
            total_cost=98.0,  # 100 * 0.48 + 100 * 0.50
            expected_profit=2.0,
        )

        # One side will pay $1 per share
        assert position.guaranteed_return == 100.0

    def test_exposure_usd(self) -> None:
        """Test exposure tracking."""
        position = ArbitragePosition(
            market_id="test-123",
            condition_id="cond-456",
            question="Test market",
            yes_order_id="order-yes",
            no_order_id="order-no",
            yes_size=100.0,
            no_size=100.0,
            yes_price=0.48,
            no_price=0.50,
            total_cost=98.0,
            expected_profit=2.0,
        )

        # Open position has exposure
        assert position.exposure_usd == 98.0

        # Resolved position has no exposure
        position.resolved = True
        assert position.exposure_usd == 0.0


class TestArbitrageScanner:
    """Tests for ArbitrageScanner class."""

    @pytest.fixture
    def mock_settings(self) -> MagicMock:
        """Create mock settings."""
        settings = MagicMock()
        settings.simulate = True
        settings.arb_min_spread = 0.01
        settings.arb_max_spread = 0.05
        settings.arb_scan_interval_ms = 2000
        settings.arb_min_liquidity = 1000.0
        return settings

    @pytest.mark.asyncio
    async def test_connect_creates_session(self, mock_settings: MagicMock) -> None:
        """Test connect creates aiohttp session."""
        scanner = ArbitrageScanner(mock_settings)
        await scanner.connect()

        assert scanner._session is not None

        await scanner.disconnect()
        assert scanner._session is None

    def test_filter_window_markets(self, mock_settings: MagicMock) -> None:
        """Test filtering for 15-minute window markets."""
        scanner = ArbitrageScanner(mock_settings)

        markets = [
            {
                "question": "Will BTC go up in 15 minutes?",
                "liquidityNum": 5000.0,
            },
            {
                "question": "Will Trump win election?",  # Not a window market
                "liquidityNum": 100000.0,
            },
            {
                "question": "SOL price 15-min window",
                "liquidityNum": 3000.0,
            },
            {
                "question": "ETH above $5k in fifteen minute window",
                "liquidityNum": 8000.0,
            },
        ]

        filtered = scanner._filter_window_markets(markets)

        # Should include the 15-minute markets with sufficient liquidity
        assert len(filtered) == 3
        questions = [m["question"] for m in filtered]
        assert "Will BTC go up in 15 minutes?" in questions
        assert "Will Trump win election?" not in questions

    def test_check_arbitrage_valid_opportunity(self, mock_settings: MagicMock) -> None:
        """Test arbitrage detection with valid opportunity."""
        scanner = ArbitrageScanner(mock_settings)

        market = {
            "id": "market-123",
            "conditionId": "cond-456",
            "question": "BTC 15-min test",
            "_clob_yes_price": 0.48,
            "_clob_no_price": 0.50,
            "_clob_yes_token": "yes-token",
            "_clob_no_token": "no-token",
            "liquidityNum": 10000.0,
            "endDate": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        }

        opp = scanner._check_arbitrage(market)

        assert opp is not None
        assert opp.spread == pytest.approx(0.02)
        assert opp.combined_price == pytest.approx(0.98)
        assert opp.profit_cents == pytest.approx(2.0)

    def test_check_arbitrage_no_opportunity(self, mock_settings: MagicMock) -> None:
        """Test arbitrage detection with no opportunity (fair pricing)."""
        scanner = ArbitrageScanner(mock_settings)

        market = {
            "id": "market-123",
            "conditionId": "cond-456",
            "question": "BTC 15-min test",
            "_clob_yes_price": 0.50,
            "_clob_no_price": 0.50,  # Combined = 1.00, no spread
            "_clob_yes_token": "yes-token",
            "_clob_no_token": "no-token",
            "liquidityNum": 10000.0,
            "endDate": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        }

        opp = scanner._check_arbitrage(market)

        # No opportunity because spread is 0
        assert opp is None

    def test_check_arbitrage_spread_too_large(self, mock_settings: MagicMock) -> None:
        """Test arbitrage detection rejects suspiciously large spreads."""
        scanner = ArbitrageScanner(mock_settings)

        market = {
            "id": "market-123",
            "conditionId": "cond-456",
            "question": "BTC 15-min test",
            "_clob_yes_price": 0.40,
            "_clob_no_price": 0.40,  # Combined = 0.80, 20% spread (likely bad data)
            "_clob_yes_token": "yes-token",
            "_clob_no_token": "no-token",
            "liquidityNum": 10000.0,
            "endDate": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        }

        opp = scanner._check_arbitrage(market)

        # Should reject because spread > max_spread (0.05)
        assert opp is None

    def test_get_best_opportunity(self, mock_settings: MagicMock) -> None:
        """Test getting best opportunity."""
        scanner = ArbitrageScanner(mock_settings)

        # Manually add opportunities
        scanner._opportunities = [
            ArbitrageOpportunity(
                market_id="m1",
                condition_id="c1",
                question="Market 1",
                yes_price=0.48,
                no_price=0.50,
                combined_price=0.98,
                spread=0.02,
                yes_token_id="y1",
                no_token_id="n1",
                liquidity_usd=10000,
                end_time=datetime.now(timezone.utc) + timedelta(minutes=10),
            ),
            ArbitrageOpportunity(
                market_id="m2",
                condition_id="c2",
                question="Market 2",
                yes_price=0.47,
                no_price=0.50,
                combined_price=0.97,
                spread=0.03,  # Better spread
                yes_token_id="y2",
                no_token_id="n2",
                liquidity_usd=15000,
                end_time=datetime.now(timezone.utc) + timedelta(minutes=10),
            ),
        ]

        # Sort by spread
        scanner._opportunities.sort(key=lambda x: x.spread, reverse=True)

        best = scanner.get_best_opportunity()
        assert best is not None
        assert best.market_id == "m2"  # Higher spread


class TestArbitrageExecutor:
    """Tests for ArbitrageExecutor class."""

    @pytest.fixture
    def mock_settings(self) -> MagicMock:
        """Create mock settings."""
        settings = MagicMock()
        settings.simulate = True
        settings.arb_max_position = 100.0
        settings.arb_slippage = 0.005
        return settings

    @pytest.fixture
    def sample_opportunity(self) -> ArbitrageOpportunity:
        """Create sample opportunity."""
        return ArbitrageOpportunity(
            market_id="test-market",
            condition_id="cond-123",
            question="Will BTC be above $100k in 15 min?",
            yes_price=0.48,
            no_price=0.50,
            combined_price=0.98,
            spread=0.02,
            yes_token_id="yes-token",
            no_token_id="no-token",
            liquidity_usd=10000.0,
            end_time=datetime.now(timezone.utc) + timedelta(minutes=10),
        )

    @pytest.mark.asyncio
    async def test_connect_simulation_mode(self, mock_settings: MagicMock) -> None:
        """Test connect in simulation mode."""
        executor = ArbitrageExecutor(mock_settings)
        await executor.connect()

        # In simulation mode, no CLOB client
        assert executor._clob_client is None

        await executor.disconnect()

    @pytest.mark.asyncio
    async def test_execute_simulation(
        self,
        mock_settings: MagicMock,
        sample_opportunity: ArbitrageOpportunity,
    ) -> None:
        """Test simulated arbitrage execution."""
        executor = ArbitrageExecutor(mock_settings)
        await executor.connect()

        result = await executor.execute(sample_opportunity)

        assert result.success is True
        assert result.position is not None
        assert result.position.market_id == "test-market"
        assert result.position.total_cost > 0
        assert result.position.expected_profit > 0
        assert result.execution_time_ms > 0

        # Position should be tracked
        assert "test-market" in executor._positions

        await executor.disconnect()

    @pytest.mark.asyncio
    async def test_execute_expired_opportunity(
        self,
        mock_settings: MagicMock,
    ) -> None:
        """Test execution rejects expired opportunity."""
        executor = ArbitrageExecutor(mock_settings)
        await executor.connect()

        expired_opp = ArbitrageOpportunity(
            market_id="expired-market",
            condition_id="cond-123",
            question="Expired market",
            yes_price=0.48,
            no_price=0.50,
            combined_price=0.98,
            spread=0.02,
            yes_token_id="yes",
            no_token_id="no",
            liquidity_usd=10000.0,
            end_time=datetime.now(timezone.utc) - timedelta(minutes=5),
        )

        result = await executor.execute(expired_opp)

        assert result.success is False
        assert "expired" in result.error.lower()

        await executor.disconnect()

    @pytest.mark.asyncio
    async def test_check_resolutions(
        self,
        mock_settings: MagicMock,
        sample_opportunity: ArbitrageOpportunity,
    ) -> None:
        """Test resolution checking with mocked API."""
        executor = ArbitrageExecutor(mock_settings)
        await executor.connect()

        # Execute a trade
        await executor.execute(sample_opportunity)

        # Manually mark position as old enough to check
        position = executor._positions["test-market"]
        position.opened_at = datetime.now(timezone.utc) - timedelta(minutes=25)

        # Mock the API resolution check
        async def mock_check_resolution(condition_id: str) -> int:
            return 1  # Yes won

        executor._check_market_resolution = mock_check_resolution

        # Check resolutions
        resolved = await executor.check_resolutions()

        assert len(resolved) == 1
        assert resolved[0].resolved is True
        assert executor._total_pnl > 0

        await executor.disconnect()

    @pytest.mark.asyncio
    async def test_get_total_exposure(
        self,
        mock_settings: MagicMock,
        sample_opportunity: ArbitrageOpportunity,
    ) -> None:
        """Test total exposure calculation."""
        executor = ArbitrageExecutor(mock_settings)
        await executor.connect()

        # No exposure initially
        assert executor.get_total_exposure() == 0.0

        # Execute a trade
        await executor.execute(sample_opportunity)

        # Should have exposure now
        assert executor.get_total_exposure() > 0

        await executor.disconnect()

    def test_get_stats(self, mock_settings: MagicMock) -> None:
        """Test statistics retrieval."""
        executor = ArbitrageExecutor(mock_settings)

        stats = executor.get_stats()

        assert "open_positions" in stats
        assert "total_trades" in stats
        assert "total_pnl" in stats
        assert "avg_execution_ms" in stats


class TestArbitrageBot:
    """Tests for ArbitrageBot orchestrator."""

    @pytest.fixture
    def mock_settings(self) -> MagicMock:
        """Create mock settings."""
        settings = MagicMock()
        settings.simulate = True
        settings.arb_enabled = True
        settings.arb_min_spread = 0.01
        settings.arb_max_spread = 0.05
        settings.arb_scan_interval_ms = 100  # Fast for testing
        settings.arb_min_liquidity = 1000.0
        settings.arb_max_position = 100.0
        settings.arb_slippage = 0.005
        return settings

    def test_initialization(self, mock_settings: MagicMock) -> None:
        """Test bot initialization."""
        bot = ArbitrageBot(mock_settings)

        assert bot.scanner is not None
        assert bot.executor is not None
        assert bot._running is False

    def test_request_shutdown(self, mock_settings: MagicMock) -> None:
        """Test shutdown request."""
        bot = ArbitrageBot(mock_settings)
        bot._running = True

        bot.request_shutdown()

        assert bot._running is False
        assert bot._shutdown_event.is_set()
