"""Tests for StateMachine component."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.core.state_machine import (
    StateMachine,
    BotState,
    StateMachineState,
    StateTransition,
    InvalidTransitionError,
    VALID_TRANSITIONS,
)


@pytest.fixture
def state_machine(mock_settings):
    """Create StateMachine instance for testing."""
    return StateMachine(mock_settings)


class TestBotState:
    """Tests for BotState enum."""

    def test_all_states_defined(self):
        """Test all expected states are defined."""
        assert BotState.INITIALIZING.value == "initializing"
        assert BotState.RUNNING.value == "running"
        assert BotState.PAUSED.value == "paused"
        assert BotState.STOPPING.value == "stopping"
        assert BotState.STOPPED.value == "stopped"
        assert BotState.ERROR.value == "error"


class TestValidTransitions:
    """Tests for state transition rules."""

    def test_initializing_transitions(self):
        """Test valid transitions from INITIALIZING."""
        valid = VALID_TRANSITIONS[BotState.INITIALIZING]
        assert BotState.RUNNING in valid
        assert BotState.ERROR in valid
        assert BotState.STOPPED in valid

    def test_running_transitions(self):
        """Test valid transitions from RUNNING."""
        valid = VALID_TRANSITIONS[BotState.RUNNING]
        assert BotState.PAUSED in valid
        assert BotState.STOPPING in valid
        assert BotState.ERROR in valid

    def test_paused_transitions(self):
        """Test valid transitions from PAUSED."""
        valid = VALID_TRANSITIONS[BotState.PAUSED]
        assert BotState.RUNNING in valid
        assert BotState.STOPPING in valid
        assert BotState.ERROR in valid

    def test_stopping_transitions(self):
        """Test valid transitions from STOPPING."""
        valid = VALID_TRANSITIONS[BotState.STOPPING]
        assert BotState.STOPPED in valid
        assert BotState.ERROR in valid

    def test_stopped_is_terminal(self):
        """Test STOPPED is terminal state."""
        assert VALID_TRANSITIONS[BotState.STOPPED] == set()

    def test_error_recovery(self):
        """Test ERROR can recover or stop."""
        valid = VALID_TRANSITIONS[BotState.ERROR]
        assert BotState.INITIALIZING in valid
        assert BotState.STOPPED in valid


class TestStateMachineState:
    """Tests for StateMachineState dataclass."""

    def test_default_state(self):
        """Test default state is INITIALIZING."""
        state = StateMachineState()
        assert state.current_state == BotState.INITIALIZING

    def test_to_dict(self):
        """Test serialization to dictionary."""
        state = StateMachineState()
        state.transition_count = 5

        data = state.to_dict()

        assert data["current_state"] == "initializing"
        assert data["transition_count"] == 5
        assert "saved_at" in data

    def test_from_dict(self):
        """Test deserialization from dictionary."""
        data = {
            "current_state": "running",
            "previous_state": "initializing",
            "state_entered_at": "2024-01-01T00:00:00+00:00",
            "transition_reason": "startup",
            "transition_count": 1,
        }

        state = StateMachineState.from_dict(data)

        assert state.current_state == BotState.RUNNING
        assert state.previous_state == BotState.INITIALIZING
        assert state.transition_count == 1


class TestStateTransition:
    """Tests for StateTransition dataclass."""

    def test_to_dict(self):
        """Test serialization."""
        transition = StateTransition(
            from_state=BotState.INITIALIZING,
            to_state=BotState.RUNNING,
            reason="startup_complete",
        )

        data = transition.to_dict()

        assert data["from_state"] == "initializing"
        assert data["to_state"] == "running"
        assert data["reason"] == "startup_complete"
        assert "timestamp" in data


class TestStateMachine:
    """Tests for StateMachine class."""

    def test_initial_state(self, state_machine):
        """Test initial state is INITIALIZING."""
        assert state_machine.get_state() == BotState.INITIALIZING

    @pytest.mark.asyncio
    async def test_valid_transition(self, state_machine):
        """Test valid state transition."""
        result = await state_machine.transition_to(
            BotState.RUNNING, "startup_complete"
        )

        assert result is True
        assert state_machine.get_state() == BotState.RUNNING
        assert state_machine.state.previous_state == BotState.INITIALIZING
        assert state_machine.state.transition_reason == "startup_complete"

    @pytest.mark.asyncio
    async def test_invalid_transition_raises(self, state_machine):
        """Test invalid transition raises error."""
        # From INITIALIZING, can't go directly to PAUSED
        with pytest.raises(InvalidTransitionError):
            await state_machine.transition_to(BotState.PAUSED, "invalid")

    @pytest.mark.asyncio
    async def test_transition_to_error_sets_message(self, state_machine):
        """Test transitioning to ERROR sets error message."""
        await state_machine.transition_to(
            BotState.ERROR, "error_occurred", error_message="Test error"
        )

        assert state_machine.get_state() == BotState.ERROR
        assert state_machine.state.error_message == "Test error"

    @pytest.mark.asyncio
    async def test_transition_to_paused_sets_reason(self, state_machine):
        """Test transitioning to PAUSED sets pause reason."""
        await state_machine.transition_to(BotState.RUNNING, "startup")
        await state_machine.transition_to(BotState.PAUSED, "user_requested")

        assert state_machine.get_state() == BotState.PAUSED
        assert state_machine.state.pause_reason == "user_requested"

    @pytest.mark.asyncio
    async def test_start(self, state_machine):
        """Test start() helper method."""
        await state_machine.start()
        assert state_machine.get_state() == BotState.RUNNING

    @pytest.mark.asyncio
    async def test_pause(self, state_machine):
        """Test pause() helper method."""
        await state_machine.start()
        await state_machine.pause("test_pause")

        assert state_machine.get_state() == BotState.PAUSED

    @pytest.mark.asyncio
    async def test_resume(self, state_machine):
        """Test resume() helper method."""
        await state_machine.start()
        await state_machine.pause("test_pause")
        await state_machine.resume()

        assert state_machine.get_state() == BotState.RUNNING

    @pytest.mark.asyncio
    async def test_stop(self, state_machine):
        """Test stop() helper method."""
        await state_machine.start()
        await state_machine.stop("shutdown_requested")

        assert state_machine.get_state() == BotState.STOPPING

    @pytest.mark.asyncio
    async def test_complete_shutdown(self, state_machine):
        """Test complete_shutdown() helper method."""
        await state_machine.start()
        await state_machine.stop()
        await state_machine.complete_shutdown()

        assert state_machine.get_state() == BotState.STOPPED

    def test_is_running(self, state_machine):
        """Test is_running() check."""
        assert state_machine.is_running() is False

    @pytest.mark.asyncio
    async def test_is_running_true(self, state_machine):
        """Test is_running() returns True when running."""
        await state_machine.start()
        assert state_machine.is_running() is True

    def test_is_paused(self, state_machine):
        """Test is_paused() check."""
        assert state_machine.is_paused() is False

    def test_can_trade(self, state_machine):
        """Test can_trade() check."""
        assert state_machine.can_trade() is False

    @pytest.mark.asyncio
    async def test_can_trade_true(self, state_machine):
        """Test can_trade() returns True when running."""
        await state_machine.start()
        assert state_machine.can_trade() is True

    def test_get_state_info(self, state_machine):
        """Test get_state_info() returns detailed info."""
        info = state_machine.get_state_info()

        assert "state" in info
        assert "previous_state" in info
        assert "entered_at" in info
        assert "duration_seconds" in info
        assert "transition_count" in info

    @pytest.mark.asyncio
    async def test_track_position(self, state_machine):
        """Test position tracking."""
        position_data = {"shares": 100, "avg_price": 0.55}
        state_machine.track_position("market-123", position_data)
        # Wait for async task to complete
        await asyncio.sleep(0.01)

        assert "market-123" in state_machine.state.open_positions
        assert state_machine.state.open_positions["market-123"] == position_data

    @pytest.mark.asyncio
    async def test_remove_position(self, state_machine):
        """Test position removal."""
        state_machine.state.open_positions["market-123"] = {"shares": 100}
        state_machine.remove_position("market-123")
        # Wait for async task to complete
        await asyncio.sleep(0.01)

        assert "market-123" not in state_machine.state.open_positions

    @pytest.mark.asyncio
    async def test_get_tracked_positions(self, state_machine):
        """Test getting tracked positions."""
        state_machine.state.open_positions["market-1"] = {"shares": 100}
        state_machine.state.open_positions["market-2"] = {"shares": 200}

        positions = state_machine.get_tracked_positions()

        assert len(positions) == 2
        assert "market-1" in positions
        assert "market-2" in positions

    @pytest.mark.asyncio
    async def test_transition_callback(self, state_machine):
        """Test transition callbacks are called."""
        callback_results = []

        async def test_callback(from_state, to_state, reason):
            callback_results.append((from_state, to_state, reason))

        state_machine.register_transition_callback(test_callback)
        await state_machine.start()

        assert len(callback_results) == 1
        assert callback_results[0][0] == BotState.INITIALIZING
        assert callback_results[0][1] == BotState.RUNNING

    @pytest.mark.asyncio
    async def test_transition_increments_count(self, state_machine):
        """Test transition count increments."""
        assert state_machine.state.transition_count == 0

        await state_machine.start()
        assert state_machine.state.transition_count == 1

        await state_machine.pause("test")
        assert state_machine.state.transition_count == 2
