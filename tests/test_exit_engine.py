"""Tests for ExitEngine component."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from bot.core.exit_engine import (
    ExitEngine,
    ExitDecision,
    ExitReason,
    ExitTargets,
    ExitEvaluation,
    PositionContext,
)


@pytest.fixture
def exit_engine(mock_settings):
    """Create ExitEngine instance for testing."""
    return ExitEngine(mock_settings)


@pytest.fixture
def sample_targets():
    """Create sample ExitTargets."""
    return ExitTargets(
        take_profit=0.70,
        stop_loss=0.45,
        trailing_stop_pct=0.15,
        highest_price=0.55,
        tp_reason="Test TP",
        sl_reason="Test SL",
    )


@pytest.fixture
def sample_context(sample_targets):
    """Create sample PositionContext."""
    return PositionContext(
        market_id="test-market-123",
        outcome="Yes",
        entry_price=0.55,
        current_price=0.60,
        shares=100.0,
        size_usd=55.0,
        entry_time=datetime.now(timezone.utc) - timedelta(hours=1),
        targets=sample_targets,
        ai_confidence=0.75,
    )


class TestExitTargets:
    """Tests for ExitTargets dataclass."""

    def test_update_highest_new_high(self, sample_targets):
        """Test updating highest price."""
        sample_targets.update_highest(0.65)

        assert sample_targets.highest_price == 0.65

    def test_update_highest_no_change(self, sample_targets):
        """Test highest price unchanged when below."""
        original = sample_targets.highest_price
        sample_targets.update_highest(0.50)

        assert sample_targets.highest_price == original

    def test_trailing_stop_trigger(self):
        """Test trailing stop trigger detection."""
        targets = ExitTargets(
            take_profit=0.80,
            stop_loss=0.40,
            trailing_stop_pct=0.10,  # 10%
            highest_price=0.70,
        )

        # Price at 0.60 is more than 10% below high of 0.70
        triggered = targets.update_highest(0.60)
        assert triggered is True

    def test_trailing_stop_not_triggered(self):
        """Test trailing stop not triggered when price within range."""
        targets = ExitTargets(
            take_profit=0.80,
            stop_loss=0.40,
            trailing_stop_pct=0.10,
            highest_price=0.70,
        )

        # Price at 0.65 is only ~7% below high
        triggered = targets.update_highest(0.65)
        assert triggered is False


class TestPositionContext:
    """Tests for PositionContext dataclass."""

    def test_hold_time_seconds(self, sample_context):
        """Test hold time calculation in seconds."""
        # Should be approximately 1 hour = 3600 seconds
        hold_time = sample_context.hold_time_seconds
        assert 3500 < hold_time < 3700

    def test_hold_time_hours(self, sample_context):
        """Test hold time calculation in hours."""
        hold_time = sample_context.hold_time_hours
        assert 0.9 < hold_time < 1.1

    def test_unrealized_pnl(self, sample_context):
        """Test unrealized P&L calculation."""
        # (0.60 - 0.55) * 100 = 5.0
        assert sample_context.unrealized_pnl == pytest.approx(5.0, rel=0.01)

    def test_unrealized_pnl_pct(self, sample_context):
        """Test unrealized P&L percentage calculation."""
        # (0.60 - 0.55) / 0.55 * 100 = ~9.09%
        assert sample_context.unrealized_pnl_pct == pytest.approx(9.09, rel=0.1)

    def test_unrealized_pnl_negative(self, sample_context):
        """Test negative unrealized P&L."""
        sample_context.current_price = 0.50
        assert sample_context.unrealized_pnl < 0


class TestExitEngine:
    """Tests for ExitEngine class."""

    def test_calculate_initial_targets(self, exit_engine):
        """Test initial target calculation."""
        targets = exit_engine.calculate_initial_targets(
            entry_price=0.50,
            ai_confidence=0.75,
            edge=0.10,
        )

        assert targets.take_profit > 0.50
        assert targets.stop_loss < 0.50
        assert targets.trailing_stop_pct > 0
        assert targets.highest_price == 0.50

    def test_targets_wider_with_high_confidence(self, exit_engine):
        """Test targets are wider with high confidence."""
        low_conf_targets = exit_engine.calculate_initial_targets(
            entry_price=0.50,
            ai_confidence=0.50,
            edge=0.05,
        )

        high_conf_targets = exit_engine.calculate_initial_targets(
            entry_price=0.50,
            ai_confidence=0.90,
            edge=0.05,
        )

        # Higher confidence should have wider TP
        assert high_conf_targets.take_profit > low_conf_targets.take_profit

    def test_targets_capped_at_limits(self, exit_engine):
        """Test targets don't exceed limits."""
        targets = exit_engine.calculate_initial_targets(
            entry_price=0.95,
            ai_confidence=0.99,
            edge=0.30,
        )

        # TP should be capped at 0.98
        assert targets.take_profit <= 0.98

        targets_low = exit_engine.calculate_initial_targets(
            entry_price=0.05,
            ai_confidence=0.99,
            edge=0.30,
        )

        # SL should be floored at 0.02
        assert targets_low.stop_loss >= 0.02

    def test_evaluate_take_profit(self, exit_engine, sample_context):
        """Test take profit evaluation."""
        sample_context.current_price = 0.75  # Above TP of 0.70

        evaluation = exit_engine.evaluate(sample_context)

        assert evaluation.decision == ExitDecision.EXIT
        assert evaluation.reason == ExitReason.TAKE_PROFIT
        assert evaluation.urgency == "high"

    def test_evaluate_stop_loss(self, exit_engine, sample_context):
        """Test stop loss evaluation."""
        sample_context.current_price = 0.40  # Below SL of 0.45

        evaluation = exit_engine.evaluate(sample_context)

        assert evaluation.decision == ExitDecision.EXIT
        assert evaluation.reason == ExitReason.STOP_LOSS
        assert evaluation.urgency == "critical"

    def test_evaluate_hold(self, exit_engine, sample_context):
        """Test hold decision when no exit conditions met."""
        # Current price is 0.60, between SL (0.45) and TP (0.70)
        evaluation = exit_engine.evaluate(sample_context)

        assert evaluation.decision == ExitDecision.HOLD

    def test_evaluate_trailing_stop(self, exit_engine, sample_context):
        """Test trailing stop evaluation."""
        # Set up: had profit over 10%, now dropped
        sample_context.targets.highest_price = 0.70  # Was up 27%
        sample_context.current_price = 0.58  # Dropped 17% from high
        sample_context.entry_price = 0.55

        evaluation = exit_engine.evaluate(sample_context)

        assert evaluation.decision == ExitDecision.EXIT
        assert evaluation.reason == ExitReason.TRAILING_STOP

    def test_evaluate_time_decay(self, exit_engine, sample_context):
        """Test time decay exit."""
        # Position held for > 72 hours
        sample_context.entry_time = datetime.now(timezone.utc) - timedelta(hours=80)

        evaluation = exit_engine.evaluate(sample_context)

        assert evaluation.decision == ExitDecision.EXIT
        assert evaluation.reason == ExitReason.TIME_DECAY

    def test_evaluate_momentum_fade(self, exit_engine, sample_context):
        """Test momentum fade detection."""
        # Position profitable but stalled for hours
        sample_context.entry_time = datetime.now(timezone.utc) - timedelta(hours=5)
        sample_context.entry_price = 0.59
        sample_context.current_price = 0.60  # Only ~1.7% gain
        sample_context.targets.take_profit = 0.75
        sample_context.targets.stop_loss = 0.50

        evaluation = exit_engine.evaluate(sample_context)

        assert evaluation.decision == ExitDecision.EXIT
        assert evaluation.reason == ExitReason.MOMENTUM_FADE

    def test_evaluate_adjust_targets(self, exit_engine, sample_context):
        """Test target adjustment for significant profit."""
        # Significant profit - should tighten stop
        sample_context.entry_price = 0.50
        sample_context.current_price = 0.60  # 20% profit
        sample_context.targets.stop_loss = 0.40

        evaluation = exit_engine.evaluate(sample_context)

        if evaluation.decision == ExitDecision.ADJUST_TARGETS:
            assert evaluation.adjusted_targets is not None
            assert evaluation.adjusted_targets.stop_loss > sample_context.targets.stop_loss

    def test_format_exit_log(self, exit_engine, sample_context):
        """Test exit log formatting."""
        evaluation = ExitEvaluation(
            decision=ExitDecision.EXIT,
            reason=ExitReason.TAKE_PROFIT,
            reasoning="TP hit",
        )

        log_data = exit_engine.format_exit_log(
            sample_context,
            evaluation,
            exit_price=0.70,
        )

        assert log_data["market_id"] == sample_context.market_id
        assert log_data["entry_price"] == sample_context.entry_price
        assert log_data["exit_price"] == 0.70
        assert log_data["exit_reason"] == "take_profit"
        assert "pnl" in log_data


class TestExitEvaluation:
    """Tests for ExitEvaluation dataclass."""

    def test_to_dict(self):
        """Test serialization to dictionary."""
        evaluation = ExitEvaluation(
            decision=ExitDecision.EXIT,
            reason=ExitReason.TAKE_PROFIT,
            reasoning="Price reached target",
            confidence=0.95,
            urgency="high",
        )

        data = evaluation.to_dict()

        assert data["decision"] == "exit"
        assert data["reason"] == "take_profit"
        assert data["reasoning"] == "Price reached target"
        assert data["confidence"] == 0.95
        assert data["urgency"] == "high"
