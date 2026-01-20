"""Tests for RiskEnforcer component."""

import asyncio
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.core.risk_enforcer import (
    RiskEnforcer,
    RiskCheckResult,
    RiskViolationType,
    DailyLimits,
)


@pytest.fixture
def mock_settings():
    """Create mock settings."""
    settings = MagicMock()
    settings.min_confidence = 0.70
    settings.min_edge_pct = 0.05
    settings.min_liquidity_usd = 5000.0
    settings.max_position_pct = 0.20
    settings.max_exposure_pct = 0.70
    settings.max_daily_trades = 20
    settings.max_trades_per_market = 3
    settings.drawdown_pause_pct = 0.40
    settings.initial_bankroll = 1000.0
    return settings


@pytest.fixture
def risk_enforcer(mock_settings):
    """Create RiskEnforcer instance for testing."""
    return RiskEnforcer(mock_settings)


class TestRiskCheckResult:
    """Tests for RiskCheckResult dataclass."""

    def test_initial_allowed(self):
        """Test result is initially allowed."""
        result = RiskCheckResult()
        assert result.allowed is True
        assert len(result.violations) == 0

    def test_add_violation(self):
        """Test adding a violation."""
        result = RiskCheckResult()
        result.add_violation(
            RiskViolationType.POSITION_SIZE_EXCEEDED,
            "Position too large"
        )

        assert result.allowed is False
        assert len(result.violations) == 1
        assert RiskViolationType.POSITION_SIZE_EXCEEDED in result.violations
        assert "Position too large" in result.messages


class TestDailyLimits:
    """Tests for DailyLimits dataclass."""

    def test_initial_values(self):
        """Test initial values."""
        limits = DailyLimits()
        assert limits.trades_count == 0
        assert limits.date == date.today()

    def test_reset_if_new_day(self):
        """Test reset on new day."""
        limits = DailyLimits()
        limits.trades_count = 10
        limits.date = date(2020, 1, 1)  # Old date

        reset = limits.reset_if_new_day()

        assert reset is True
        assert limits.trades_count == 0
        assert limits.date == date.today()

    def test_no_reset_same_day(self):
        """Test no reset on same day."""
        limits = DailyLimits()
        limits.trades_count = 5

        reset = limits.reset_if_new_day()

        assert reset is False
        assert limits.trades_count == 5


class TestRiskEnforcer:
    """Tests for RiskEnforcer class."""

    @pytest.mark.asyncio
    async def test_check_trade_allowed(self, risk_enforcer):
        """Test trade is allowed when all conditions met."""
        result = await risk_enforcer.check_trade(
            market_id="market-123",
            size_usd=50.0,
            current_price=0.55,
            confidence=0.80,
            edge=0.10,
            liquidity_usd=50000.0,
        )

        assert result.allowed is True
        assert len(result.violations) == 0

    @pytest.mark.asyncio
    async def test_check_trade_low_confidence(self, risk_enforcer):
        """Test trade blocked for low confidence."""
        result = await risk_enforcer.check_trade(
            market_id="market-123",
            size_usd=50.0,
            current_price=0.55,
            confidence=0.50,  # Below 0.70 threshold
            edge=0.10,
            liquidity_usd=50000.0,
        )

        assert result.allowed is False
        assert RiskViolationType.MIN_CONFIDENCE_NOT_MET in result.violations

    @pytest.mark.asyncio
    async def test_check_trade_low_edge(self, risk_enforcer):
        """Test trade blocked for low edge."""
        result = await risk_enforcer.check_trade(
            market_id="market-123",
            size_usd=50.0,
            current_price=0.55,
            confidence=0.80,
            edge=0.02,  # Below 0.05 threshold
            liquidity_usd=50000.0,
        )

        assert result.allowed is False
        assert RiskViolationType.MIN_EDGE_NOT_MET in result.violations

    @pytest.mark.asyncio
    async def test_check_trade_low_liquidity(self, risk_enforcer):
        """Test trade blocked for low liquidity."""
        result = await risk_enforcer.check_trade(
            market_id="market-123",
            size_usd=50.0,
            current_price=0.55,
            confidence=0.80,
            edge=0.10,
            liquidity_usd=1000.0,  # Below 5000 threshold
        )

        assert result.allowed is False
        assert RiskViolationType.MIN_LIQUIDITY_NOT_MET in result.violations

    @pytest.mark.asyncio
    async def test_check_trade_position_size_exceeded(self, risk_enforcer):
        """Test trade blocked for position size exceeded."""
        result = await risk_enforcer.check_trade(
            market_id="market-123",
            size_usd=300.0,  # > 20% of $1000 = $200
            current_price=0.55,
            confidence=0.80,
            edge=0.10,
            liquidity_usd=50000.0,
        )

        assert result.allowed is False
        assert RiskViolationType.POSITION_SIZE_EXCEEDED in result.violations
        assert result.adjusted_size == 200.0  # Suggested adjustment

    @pytest.mark.asyncio
    async def test_check_trade_daily_limit(self, risk_enforcer):
        """Test trade blocked for daily limit."""
        # Record 20 trades
        for i in range(20):
            risk_enforcer.record_trade(f"market-{i}", 10.0)

        result = await risk_enforcer.check_trade(
            market_id="market-new",
            size_usd=50.0,
            current_price=0.55,
            confidence=0.80,
            edge=0.10,
            liquidity_usd=50000.0,
        )

        assert result.allowed is False
        assert RiskViolationType.DAILY_TRADE_LIMIT in result.violations

    @pytest.mark.asyncio
    async def test_check_trade_market_limit(self, risk_enforcer):
        """Test trade blocked for per-market limit."""
        # Record 3 trades for same market
        for _ in range(3):
            risk_enforcer.record_trade("market-123", 10.0)

        result = await risk_enforcer.check_trade(
            market_id="market-123",
            size_usd=50.0,
            current_price=0.55,
            confidence=0.80,
            edge=0.10,
            liquidity_usd=50000.0,
        )

        assert result.allowed is False
        assert RiskViolationType.MARKET_TRADE_LIMIT in result.violations

    def test_record_trade(self, risk_enforcer):
        """Test recording a trade."""
        risk_enforcer.record_trade("market-123", 50.0)

        assert risk_enforcer._daily.trades_count == 1
        assert risk_enforcer._daily.markets_traded.get("market-123") == 1
        assert risk_enforcer._daily.total_volume_usd == 50.0

    def test_record_multiple_trades(self, risk_enforcer):
        """Test recording multiple trades."""
        risk_enforcer.record_trade("market-123", 50.0)
        risk_enforcer.record_trade("market-123", 30.0)
        risk_enforcer.record_trade("market-456", 20.0)

        assert risk_enforcer._daily.trades_count == 3
        assert risk_enforcer._daily.markets_traded.get("market-123") == 2
        assert risk_enforcer._daily.markets_traded.get("market-456") == 1

    def test_record_pnl(self, risk_enforcer):
        """Test recording P&L."""
        risk_enforcer.record_pnl(10.0)
        risk_enforcer.record_pnl(-5.0)

        assert risk_enforcer._daily.realized_pnl == 5.0

    def test_get_daily_stats(self, risk_enforcer):
        """Test getting daily stats."""
        risk_enforcer.record_trade("market-123", 50.0)
        risk_enforcer.record_trade("market-456", 30.0)
        risk_enforcer.record_pnl(15.0)

        stats = risk_enforcer.get_daily_stats()

        assert stats["trades_count"] == 2
        assert stats["markets_traded"] == 2
        assert stats["total_volume_usd"] == 80.0
        assert stats["realized_pnl"] == 15.0
        assert stats["trades_remaining"] == 18

    def test_get_risk_status(self, risk_enforcer):
        """Test getting risk status."""
        status = risk_enforcer.get_risk_status()

        assert "balance" in status
        assert "exposure" in status
        assert "exposure_pct" in status
        assert "max_exposure_pct" in status
        assert "daily_stats" in status

    def test_update_positions(self, risk_enforcer):
        """Test updating positions cache."""
        positions = {
            "market-1": {"size_usd": 100},
            "market-2": {"size_usd": 50},
        }

        risk_enforcer.update_positions(positions)

        assert len(risk_enforcer._open_positions) == 2

    @pytest.mark.asyncio
    async def test_exposure_limit(self, risk_enforcer):
        """Test exposure limit enforcement."""
        # Set up existing exposure
        risk_enforcer._open_positions = {
            "market-1": {"size_usd": 600},  # Already at 60% exposure
        }

        result = await risk_enforcer.check_trade(
            market_id="market-new",
            size_usd=200.0,  # Would push to 80% > 70%
            current_price=0.55,
            confidence=0.80,
            edge=0.10,
            liquidity_usd=50000.0,
        )

        assert result.allowed is False
        assert RiskViolationType.EXPOSURE_LIMIT_EXCEEDED in result.violations

    @pytest.mark.asyncio
    async def test_multiple_violations(self, risk_enforcer):
        """Test multiple violations are captured."""
        result = await risk_enforcer.check_trade(
            market_id="market-123",
            size_usd=50.0,
            current_price=0.55,
            confidence=0.50,  # Violation 1
            edge=0.02,  # Violation 2
            liquidity_usd=1000.0,  # Violation 3
        )

        assert result.allowed is False
        assert len(result.violations) >= 3
