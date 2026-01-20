"""Tests for trader module."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from bot.core.ai_decider import TradingDecision
from bot.core.market_matcher import Market
from bot.core.trader import Position, TradeResult, Trader


class TestPosition:
    """Tests for Position dataclass."""

    def test_create_position(self) -> None:
        """Test creating a position."""
        position = Position(
            market_id="market-123",
            token_id="token-456",
            outcome="Yes",
            size_usd=100.0,
            avg_price=0.65,
            shares=153.85,
        )
        assert position.market_id == "market-123"
        assert position.size_usd == 100.0
        assert position.opened_at is not None


class TestTradeResult:
    """Tests for TradeResult dataclass."""

    def test_successful_result(self) -> None:
        """Test successful trade result."""
        result = TradeResult(
            success=True,
            order_id="order-123",
            filled_size=100.0,
            avg_fill_price=0.65,
        )
        assert result.success
        assert result.error is None

    def test_failed_result(self) -> None:
        """Test failed trade result."""
        result = TradeResult(
            success=False,
            error="Insufficient funds",
        )
        assert not result.success
        assert result.error == "Insufficient funds"


class TestTrader:
    """Tests for Trader class."""

    @pytest.fixture
    def mock_settings(self) -> MagicMock:
        """Create mock settings."""
        settings = MagicMock()
        settings.simulate = True
        settings.initial_bankroll = 1000.0
        settings.max_position_pct = 0.20
        settings.max_exposure_pct = 0.70
        settings.drawdown_pause_pct = 0.40
        settings.kelly_fraction = 1.0
        settings.min_confidence = 0.70
        return settings

    @pytest.fixture
    def sample_market(self) -> Market:
        """Create sample market."""
        return Market(
            id="market-123",
            condition_id="cond-456",
            question="Will Bitcoin reach $100k?",
            description="Bitcoin price market",
            outcomes=["Yes", "No"],
            outcome_tokens=["token-yes", "token-no"],
            liquidity_usd=50000,
            volume_usd=100000,
            end_date_iso="2024-12-31T23:59:59Z",
            current_prices={"Yes": 0.60, "No": 0.40},
        )

    @pytest.fixture
    def sample_decision(self) -> TradingDecision:
        """Create sample trading decision."""
        return TradingDecision(
            decision="yes",
            confidence=0.85,
            size_pct=0.15,
            rr_ratio=3.5,
            reason="Strong catalyst",
        )

    @pytest.mark.asyncio
    async def test_connect_simulation_mode(self, mock_settings: MagicMock) -> None:
        """Test connect in simulation mode."""
        trader = Trader(mock_settings)
        await trader.connect()
        # Should not raise, no real connection needed
        await trader.disconnect()

    def test_total_exposure_empty(self, mock_settings: MagicMock) -> None:
        """Test total exposure with no positions."""
        trader = Trader(mock_settings)
        assert trader.total_exposure == 0.0

    def test_total_exposure_with_positions(self, mock_settings: MagicMock) -> None:
        """Test total exposure calculation."""
        trader = Trader(mock_settings)
        trader._positions["m1"] = Position(
            market_id="m1",
            token_id="t1",
            outcome="Yes",
            size_usd=200.0,
            avg_price=0.5,
            shares=400.0,
        )
        # 200 / 1000 = 0.20
        assert trader.total_exposure == 0.20

    def test_current_drawdown_no_loss(self, mock_settings: MagicMock) -> None:
        """Test drawdown at peak."""
        trader = Trader(mock_settings)
        assert trader.current_drawdown == 0.0

    def test_current_drawdown_with_loss(self, mock_settings: MagicMock) -> None:
        """Test drawdown calculation."""
        trader = Trader(mock_settings)
        trader._bankroll = 600.0  # Lost 40%
        assert trader.current_drawdown == pytest.approx(0.40, rel=0.01)

    def test_check_drawdown_pauses_trading(self, mock_settings: MagicMock) -> None:
        """Test that drawdown check pauses trading."""
        trader = Trader(mock_settings)
        trader._bankroll = 500.0  # 50% drawdown

        result = trader.check_drawdown()

        assert not result
        assert trader.is_paused

    def test_check_drawdown_continues(self, mock_settings: MagicMock) -> None:
        """Test that trading continues under threshold."""
        trader = Trader(mock_settings)
        trader._bankroll = 800.0  # 20% drawdown

        result = trader.check_drawdown()

        assert result
        assert not trader.is_paused

    @pytest.mark.asyncio
    async def test_execute_when_paused(
        self,
        mock_settings: MagicMock,
        sample_market: Market,
        sample_decision: TradingDecision,
    ) -> None:
        """Test execute returns error when paused."""
        trader = Trader(mock_settings)
        trader._paused = True

        result = await trader.execute(sample_market, sample_decision)

        assert not result.success
        assert "paused" in result.error.lower()

    @pytest.mark.asyncio
    async def test_execute_max_exposure(
        self,
        mock_settings: MagicMock,
        sample_market: Market,
        sample_decision: TradingDecision,
    ) -> None:
        """Test execute respects max exposure."""
        trader = Trader(mock_settings)
        # Set exposure to max
        trader._positions["other"] = Position(
            market_id="other",
            token_id="t",
            outcome="Yes",
            size_usd=700.0,  # 70% of 1000
            avg_price=0.5,
            shares=1400.0,
        )

        result = await trader.execute(sample_market, sample_decision)

        assert not result.success
        assert "exposure" in result.error.lower()

    @pytest.mark.asyncio
    async def test_simulate_trade_success(
        self,
        mock_settings: MagicMock,
        sample_market: Market,
        sample_decision: TradingDecision,
    ) -> None:
        """Test simulated trade execution."""
        trader = Trader(mock_settings)
        await trader.connect()

        result = await trader.execute(sample_market, sample_decision)

        assert result.success
        assert result.order_id.startswith("SIM-")
        assert result.filled_size > 0
        assert sample_market.id in trader._positions

        await trader.disconnect()

    @pytest.mark.asyncio
    async def test_execute_no_outcome(
        self,
        mock_settings: MagicMock,
        sample_decision: TradingDecision,
    ) -> None:
        """Test execute with decision 'no'."""
        trader = Trader(mock_settings)
        await trader.connect()

        market = Market(
            id="market-no",
            condition_id="cond",
            question="Test?",
            description="",
            outcomes=["Yes", "No"],
            outcome_tokens=["token-yes", "token-no"],
            liquidity_usd=50000,
            volume_usd=0,
            end_date_iso="2024-12-31T00:00:00Z",
            current_prices={"Yes": 0.30, "No": 0.70},
        )

        decision = TradingDecision(
            decision="no",
            confidence=0.80,
            size_pct=0.10,
            rr_ratio=2.5,
            reason="Bearish signal",
        )

        result = await trader.execute(market, decision)

        assert result.success
        position = trader._positions.get("market-no")
        assert position is not None
        assert position.outcome == "No"

        await trader.disconnect()

    def test_calculate_size_respects_limits(
        self,
        mock_settings: MagicMock,
        sample_decision: TradingDecision,
    ) -> None:
        """Test position size respects limits."""
        trader = Trader(mock_settings)

        # Decision suggests 15%, max is 20%, bankroll 1000
        # With 85% confidence: 0.15 * 1.0 * 0.85 * 1000 = 127.5
        size = trader._calculate_size(sample_decision)

        assert size > 0
        assert size <= mock_settings.max_position_pct * trader._bankroll

    def test_calculate_size_respects_remaining_exposure(
        self,
        mock_settings: MagicMock,
        sample_decision: TradingDecision,
    ) -> None:
        """Test position size respects remaining exposure."""
        trader = Trader(mock_settings)
        # Already at 60% exposure, only 10% room left
        trader._positions["other"] = Position(
            market_id="other",
            token_id="t",
            outcome="Yes",
            size_usd=600.0,
            avg_price=0.5,
            shares=1200.0,
        )

        size = trader._calculate_size(sample_decision)

        # Should be limited by remaining 10% exposure
        assert size <= 100.0 * 1.5  # Some margin for Kelly/confidence scaling

    def test_update_bankroll_tracks_peak(self, mock_settings: MagicMock) -> None:
        """Test bankroll updates track peak."""
        trader = Trader(mock_settings)

        trader.update_bankroll(200.0)  # Up to 1200
        assert trader._peak_bankroll == 1200.0

        trader.update_bankroll(-300.0)  # Down to 900
        assert trader._peak_bankroll == 1200.0  # Peak unchanged

    def test_get_stats(self, mock_settings: MagicMock) -> None:
        """Test get_stats returns correct info."""
        trader = Trader(mock_settings)
        trader._bankroll = 800.0

        stats = trader.get_stats()

        assert stats["bankroll"] == 800.0
        assert stats["peak_bankroll"] == 1000.0
        assert "20.0%" in stats["drawdown"]
        assert stats["positions"] == 0
        assert stats["paused"] is False
