"""Tests for HealthManager component."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from bot.core.health_manager import (
    HealthManager,
    APIStatus,
    APIHealthRecord,
)


@pytest.fixture
def health_manager(mock_settings):
    """Create HealthManager instance for testing."""
    return HealthManager(mock_settings)


class TestAPIHealthRecord:
    """Tests for APIHealthRecord dataclass."""

    def test_record_success(self):
        """Test recording a successful API call."""
        record = APIHealthRecord(name="test_api")
        record.record_success(latency_ms=150)

        assert record.status == APIStatus.HEALTHY
        assert record.latency_ms == 150
        assert record.consecutive_successes == 1
        assert record.consecutive_failures == 0
        assert record.total_checks == 1
        assert record.last_success is not None
        assert record.last_error is None

    def test_record_success_high_latency(self):
        """Test that high latency marks API as degraded."""
        record = APIHealthRecord(name="test_api")
        record.record_success(latency_ms=3000)  # 3 seconds

        assert record.status == APIStatus.DEGRADED
        assert record.consecutive_successes == 1

    def test_record_failure(self):
        """Test recording a failed API call."""
        record = APIHealthRecord(name="test_api")
        record.record_failure(error="Connection timeout")

        assert record.status == APIStatus.DEGRADED
        assert record.consecutive_failures == 1
        assert record.consecutive_successes == 0
        assert record.total_failures == 1
        assert record.last_error == "Connection timeout"

    def test_record_multiple_failures_marks_down(self):
        """Test that 3+ consecutive failures mark API as DOWN."""
        record = APIHealthRecord(name="test_api")
        record.record_failure("Error 1")
        record.record_failure("Error 2")
        record.record_failure("Error 3")

        assert record.status == APIStatus.DOWN
        assert record.consecutive_failures == 3

    def test_success_resets_failure_count(self):
        """Test that success resets consecutive failure count."""
        record = APIHealthRecord(name="test_api")
        record.record_failure("Error 1")
        record.record_failure("Error 2")
        record.record_success(latency_ms=100)

        assert record.consecutive_failures == 0
        assert record.consecutive_successes == 1
        assert record.status == APIStatus.HEALTHY

    def test_uptime_calculation(self):
        """Test uptime percentage calculation."""
        record = APIHealthRecord(name="test_api")
        record.record_success(100)
        record.record_success(100)
        record.record_failure("Error")
        record.record_success(100)

        assert record.total_checks == 4
        assert record.total_failures == 1
        assert record.uptime_pct == 75.0

    def test_to_dict(self):
        """Test serialization to dictionary."""
        record = APIHealthRecord(name="test_api")
        record.record_success(latency_ms=100)

        data = record.to_dict()

        assert data["name"] == "test_api"
        assert data["status"] == "healthy"
        assert data["latency_ms"] == 100
        assert "uptime_pct" in data


class TestHealthManager:
    """Tests for HealthManager class."""

    def test_initialization(self, health_manager):
        """Test HealthManager initializes with all APIs."""
        assert HealthManager.API_CLOB in health_manager.state.apis
        assert HealthManager.API_GAMMA in health_manager.state.apis
        assert HealthManager.API_DEEPSEEK in health_manager.state.apis
        assert HealthManager.API_NEWS in health_manager.state.apis
        assert HealthManager.API_REDIS in health_manager.state.apis

    def test_record_api_call_success(self, health_manager):
        """Test recording successful API call."""
        health_manager.record_api_call(
            HealthManager.API_CLOB,
            success=True,
            latency_ms=50,
        )

        record = health_manager.state.apis[HealthManager.API_CLOB]
        assert record.status == APIStatus.HEALTHY
        assert record.latency_ms == 50

    def test_record_api_call_failure(self, health_manager):
        """Test recording failed API call."""
        health_manager.record_api_call(
            HealthManager.API_CLOB,
            success=False,
            error="Connection refused",
        )

        record = health_manager.state.apis[HealthManager.API_CLOB]
        assert record.status == APIStatus.DEGRADED
        assert record.last_error == "Connection refused"

    def test_get_health_status(self, health_manager):
        """Test getting overall health status."""
        health_manager.record_api_call(HealthManager.API_CLOB, True, 100)
        health_manager.record_api_call(HealthManager.API_GAMMA, True, 150)

        status = health_manager.get_health_status()

        assert status["system_healthy"] is True
        assert "apis" in status
        assert HealthManager.API_CLOB in status["apis"]

    def test_get_api_status(self, health_manager):
        """Test getting status of specific API."""
        health_manager.record_api_call(HealthManager.API_CLOB, True, 100)

        status = health_manager.get_api_status(HealthManager.API_CLOB)
        assert status == APIStatus.HEALTHY

    def test_get_api_status_unknown(self, health_manager):
        """Test getting status of unknown API returns UNKNOWN."""
        status = health_manager.get_api_status("nonexistent")
        assert status == APIStatus.UNKNOWN

    def test_is_api_healthy(self, health_manager):
        """Test checking if API is healthy."""
        health_manager.record_api_call(HealthManager.API_CLOB, True, 100)

        assert health_manager.is_api_healthy(HealthManager.API_CLOB) is True

    def test_is_api_healthy_degraded(self, health_manager):
        """Test that degraded API is still considered healthy (can operate)."""
        health_manager.record_api_call(HealthManager.API_CLOB, True, 3000)

        assert health_manager.state.apis[HealthManager.API_CLOB].status == APIStatus.DEGRADED
        assert health_manager.is_api_healthy(HealthManager.API_CLOB) is True

    def test_is_api_healthy_down(self, health_manager):
        """Test that DOWN API is not healthy."""
        for _ in range(3):
            health_manager.record_api_call(HealthManager.API_CLOB, False, error="Error")

        assert health_manager.state.apis[HealthManager.API_CLOB].status == APIStatus.DOWN
        assert health_manager.is_api_healthy(HealthManager.API_CLOB) is False

    def test_system_unhealthy_critical_api_down(self, health_manager):
        """Test system becomes unhealthy when critical API is down."""
        # Mark CLOB (critical) as down
        for _ in range(3):
            health_manager.record_api_call(HealthManager.API_CLOB, False, error="Error")

        assert health_manager.is_system_healthy() is False
        assert HealthManager.API_CLOB in health_manager.get_unhealthy_apis()

    def test_system_unhealthy_multiple_apis_down(self, health_manager):
        """Test system becomes unhealthy when 2+ APIs are down."""
        # Mark 2 non-critical APIs as down
        for _ in range(3):
            health_manager.record_api_call(HealthManager.API_DEEPSEEK, False, error="Error")
            health_manager.record_api_call(HealthManager.API_NEWS, False, error="Error")

        assert health_manager.is_system_healthy() is False

    def test_system_healthy_one_noncritical_down(self, health_manager):
        """Test system stays healthy with one non-critical API down."""
        # Mark only NEWS (non-critical) as down
        for _ in range(3):
            health_manager.record_api_call(HealthManager.API_NEWS, False, error="Error")

        assert health_manager.is_system_healthy() is True

    @pytest.mark.asyncio
    async def test_start_stop(self, health_manager):
        """Test starting and stopping health manager."""
        await health_manager.start()
        assert health_manager._running is True
        assert health_manager._check_task is not None

        await health_manager.stop()
        assert health_manager._running is False

    @pytest.mark.asyncio
    async def test_callback_registration(self, health_manager):
        """Test callback registration and invocation."""
        callback_called = []

        async def test_callback(state):
            callback_called.append(state)

        health_manager.register_callback(test_callback)
        assert len(health_manager._health_callbacks) == 1
