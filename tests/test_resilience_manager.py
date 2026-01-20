"""Tests for ResilienceManager component."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.core.resilience_manager import (
    ResilienceManager,
    ResilienceAction,
    ReconnectionState,
    PauseState,
)


@pytest.fixture
def mock_settings():
    """Create mock settings."""
    settings = MagicMock()
    return settings


@pytest.fixture
def resilience_manager(mock_settings):
    """Create ResilienceManager instance for testing."""
    return ResilienceManager(mock_settings)


class TestReconnectionState:
    """Tests for ReconnectionState dataclass."""

    def test_initial_state(self):
        """Test initial state values."""
        state = ReconnectionState(api_name="test")
        assert state.attempt_count == 0
        assert state.connected is False
        assert state.should_retry() is True

    def test_next_backoff_exponential(self):
        """Test exponential backoff calculation."""
        state = ReconnectionState(api_name="test", backoff_seconds=2.0)

        # First attempt: 2 * 2^0 = 2
        state.attempt_count = 0
        assert state.next_backoff() == 2.0

        # Second attempt: 2 * 2^1 = 4
        state.attempt_count = 1
        assert state.next_backoff() == 4.0

        # Third attempt: 2 * 2^2 = 8
        state.attempt_count = 2
        assert state.next_backoff() == 8.0

    def test_next_backoff_capped(self):
        """Test backoff is capped at max."""
        state = ReconnectionState(
            api_name="test",
            backoff_seconds=100.0,
            max_backoff_seconds=300.0,
        )
        state.attempt_count = 10  # Would be huge without cap

        assert state.next_backoff() == 300.0

    def test_record_attempt_success(self):
        """Test recording successful attempt."""
        state = ReconnectionState(api_name="test")
        state.attempt_count = 3

        state.record_attempt(success=True)

        assert state.connected is True
        assert state.attempt_count == 0  # Reset on success
        assert state.last_attempt is not None

    def test_record_attempt_failure(self):
        """Test recording failed attempt."""
        state = ReconnectionState(api_name="test")

        state.record_attempt(success=False)

        assert state.connected is False
        assert state.attempt_count == 1

    def test_should_retry_limit(self):
        """Test retry limit is respected."""
        state = ReconnectionState(api_name="test", max_attempts=3)
        state.attempt_count = 3

        assert state.should_retry() is False

    def test_should_retry_when_connected(self):
        """Test no retry when connected."""
        state = ReconnectionState(api_name="test")
        state.connected = True

        assert state.should_retry() is False

    def test_reset(self):
        """Test state reset."""
        state = ReconnectionState(api_name="test")
        state.attempt_count = 5
        state.connected = False

        state.reset()

        assert state.attempt_count == 0
        assert state.connected is True


class TestPauseState:
    """Tests for PauseState dataclass."""

    def test_record_error_threshold(self):
        """Test error threshold triggers pause."""
        state = PauseState(error_threshold=3)

        assert state.record_error("Error 1") is False
        assert state.record_error("Error 2") is False
        assert state.record_error("Error 3") is True  # Threshold reached

    def test_record_error_reset_after_timeout(self):
        """Test error counter resets after timeout."""
        state = PauseState(error_threshold=3)
        state.consecutive_errors = 2
        state.last_error_time = datetime(2020, 1, 1, tzinfo=timezone.utc)  # Long ago

        # Should reset counter since last error was long ago
        result = state.record_error("New error")

        assert state.consecutive_errors == 1  # Reset and incremented
        assert result is False

    def test_record_success_resets_errors(self):
        """Test success resets error counter."""
        state = PauseState()
        state.consecutive_errors = 2

        state.record_success()

        assert state.consecutive_errors == 0

    def test_trigger_pause(self):
        """Test triggering pause."""
        state = PauseState()

        state.trigger_pause("Test reason")

        assert state.paused is True
        assert state.pause_reason == "Test reason"
        assert state.pause_time is not None

    def test_clear_pause(self):
        """Test clearing pause."""
        state = PauseState()
        state.trigger_pause("Test")

        state.clear_pause()

        assert state.paused is False
        assert state.pause_reason == ""
        assert state.pause_time is None


class TestResilienceManager:
    """Tests for ResilienceManager class."""

    def test_initialization(self, resilience_manager):
        """Test manager initializes correctly."""
        assert resilience_manager._running is False
        assert len(resilience_manager.state.reconnection_states) > 0
        assert "clob" in resilience_manager.state.reconnection_states
        assert "redis" in resilience_manager.state.reconnection_states

    @pytest.mark.asyncio
    async def test_start_stop(self, resilience_manager):
        """Test starting and stopping manager."""
        await resilience_manager.start()
        assert resilience_manager._running is True
        assert resilience_manager._recovery_task is not None

        await resilience_manager.stop()
        assert resilience_manager._running is False

    @pytest.mark.asyncio
    async def test_handle_api_success(self, resilience_manager):
        """Test handling successful API call."""
        await resilience_manager.handle_api_success("clob")

        state = resilience_manager.state.reconnection_states["clob"]
        assert state.connected is True
        assert resilience_manager.state.pause_state.consecutive_errors == 0

    @pytest.mark.asyncio
    async def test_handle_api_failure(self, resilience_manager):
        """Test handling API failure."""
        action = await resilience_manager.handle_api_failure("clob", "Connection error")

        state = resilience_manager.state.reconnection_states["clob"]
        assert state.connected is False
        assert resilience_manager.state.pause_state.consecutive_errors == 1

    @pytest.mark.asyncio
    async def test_handle_api_failure_triggers_pause(self, resilience_manager):
        """Test multiple failures trigger auto-pause."""
        resilience_manager.state.pause_state.error_threshold = 2

        await resilience_manager.handle_api_failure("clob", "Error 1")
        action = await resilience_manager.handle_api_failure("clob", "Error 2")

        assert action == ResilienceAction.PAUSE
        assert resilience_manager.state.pause_state.paused is True

    def test_register_reconnect_handler(self, resilience_manager):
        """Test registering reconnect handler."""
        async def handler():
            return True

        resilience_manager.register_reconnect_handler("test_api", handler)

        assert "test_api" in resilience_manager._reconnect_handlers

    def test_is_paused(self, resilience_manager):
        """Test pause state check."""
        assert resilience_manager.is_paused() is False

        resilience_manager.state.pause_state.paused = True
        assert resilience_manager.is_paused() is True

    def test_get_status(self, resilience_manager):
        """Test getting status."""
        status = resilience_manager.get_status()

        assert "running" in status
        assert "paused" in status
        assert "reconnection_states" in status
        assert "total_reconnections" in status

    def test_get_stats(self, resilience_manager):
        """Test getting statistics."""
        resilience_manager.state.total_reconnections = 5
        resilience_manager.state.total_auto_pauses = 2
        resilience_manager.state.total_auto_resumes = 1

        stats = resilience_manager.get_stats()

        assert stats["total_reconnections"] == 5
        assert stats["total_auto_pauses"] == 2
        assert stats["total_auto_resumes"] == 1

    @pytest.mark.asyncio
    async def test_reconnection_attempt(self, resilience_manager):
        """Test reconnection attempt."""
        success_handler = AsyncMock(return_value=True)
        resilience_manager.register_reconnect_handler("test_api", success_handler)

        # Set up reconnection state
        resilience_manager.state.reconnection_states["test_api"] = ReconnectionState(
            api_name="test_api",
            connected=False,
            backoff_seconds=0.01,  # Fast for testing
        )

        success = await resilience_manager._attempt_reconnection("test_api")

        assert success is True
        assert resilience_manager.state.total_reconnections == 1
        success_handler.assert_called_once()

    @pytest.mark.asyncio
    async def test_reconnection_failure(self, resilience_manager):
        """Test reconnection failure."""
        fail_handler = AsyncMock(return_value=False)
        resilience_manager.register_reconnect_handler("test_api", fail_handler)

        resilience_manager.state.reconnection_states["test_api"] = ReconnectionState(
            api_name="test_api",
            connected=False,
            backoff_seconds=0.01,
        )

        success = await resilience_manager._attempt_reconnection("test_api")

        assert success is False
        assert resilience_manager.state.total_reconnections == 0

    @pytest.mark.asyncio
    async def test_alert_callback(self, resilience_manager):
        """Test alert callback is called."""
        alerts = []

        async def alert_handler(level, message):
            alerts.append((level, message))

        resilience_manager.register_alert_callback(alert_handler)
        resilience_manager.state.pause_state.error_threshold = 1

        await resilience_manager.handle_api_failure("clob", "Test error")

        assert len(alerts) == 1
        assert alerts[0][0] == "warning"
        assert "auto-paused" in alerts[0][1].lower()
