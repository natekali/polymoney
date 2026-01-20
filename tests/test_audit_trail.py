"""Tests for AuditTrail component."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.core.audit_trail import (
    AuditTrail,
    AuditEvent,
    AuditEventType,
    AuditSeverity,
)


@pytest.fixture
def audit_trail():
    """Create AuditTrail instance for testing."""
    return AuditTrail()


class TestAuditEvent:
    """Tests for AuditEvent dataclass."""

    def test_create_event(self):
        """Test creating an audit event."""
        event = AuditEvent(
            event_type=AuditEventType.STATE_CHANGE,
            timestamp=datetime.now(timezone.utc),
            severity=AuditSeverity.INFO,
            message="Test message",
        )

        assert event.event_type == AuditEventType.STATE_CHANGE
        assert event.severity == AuditSeverity.INFO
        assert event.message == "Test message"

    def test_to_dict(self):
        """Test serialization to dictionary."""
        event = AuditEvent(
            event_type=AuditEventType.TRADE_ENTRY,
            timestamp=datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc),
            severity=AuditSeverity.INFO,
            message="Trade entered",
            details={"price": 0.55},
            market_id="market-123",
        )

        data = event.to_dict()

        assert data["event_type"] == "trade_entry"
        assert data["severity"] == "info"
        assert data["message"] == "Trade entered"
        assert data["details"]["price"] == 0.55
        assert data["market_id"] == "market-123"

    def test_from_dict(self):
        """Test deserialization from dictionary."""
        data = {
            "event_type": "trade_exit",
            "timestamp": "2024-01-01T12:00:00+00:00",
            "severity": "warning",
            "message": "Trade exited",
            "details": {"pnl": -5.0},
            "market_id": "market-456",
            "trade_id": "trade-789",
            "source": "bot",
        }

        event = AuditEvent.from_dict(data)

        assert event.event_type == AuditEventType.TRADE_EXIT
        assert event.severity == AuditSeverity.WARNING
        assert event.details["pnl"] == -5.0
        assert event.market_id == "market-456"


class TestAuditEventTypes:
    """Tests for AuditEventType enum."""

    def test_state_change_types(self):
        """Test state change event types exist."""
        assert AuditEventType.STATE_CHANGE.value == "state_change"
        assert AuditEventType.PAUSE.value == "pause"
        assert AuditEventType.RESUME.value == "resume"
        assert AuditEventType.SHUTDOWN.value == "shutdown"
        assert AuditEventType.STARTUP.value == "startup"

    def test_trading_types(self):
        """Test trading event types exist."""
        assert AuditEventType.TRADE_ENTRY.value == "trade_entry"
        assert AuditEventType.TRADE_EXIT.value == "trade_exit"
        assert AuditEventType.ORDER_PLACED.value == "order_placed"

    def test_system_types(self):
        """Test system event types exist."""
        assert AuditEventType.API_ERROR.value == "api_error"
        assert AuditEventType.AUTO_PAUSE.value == "auto_pause"
        assert AuditEventType.AUTO_RESUME.value == "auto_resume"


class TestAuditSeverity:
    """Tests for AuditSeverity enum."""

    def test_all_severities_exist(self):
        """Test all severity levels exist."""
        assert AuditSeverity.DEBUG.value == "debug"
        assert AuditSeverity.INFO.value == "info"
        assert AuditSeverity.WARNING.value == "warning"
        assert AuditSeverity.ERROR.value == "error"
        assert AuditSeverity.CRITICAL.value == "critical"


class TestAuditTrail:
    """Tests for AuditTrail class."""

    @pytest.mark.asyncio
    async def test_log_event(self, audit_trail):
        """Test logging an event."""
        event = await audit_trail.log_event(
            event_type=AuditEventType.STATE_CHANGE,
            message="State changed",
            severity=AuditSeverity.INFO,
        )

        assert event.event_type == AuditEventType.STATE_CHANGE
        assert event.message == "State changed"
        assert len(audit_trail._events) == 1

    @pytest.mark.asyncio
    async def test_log_event_with_details(self, audit_trail):
        """Test logging event with details."""
        event = await audit_trail.log_event(
            event_type=AuditEventType.TRADE_ENTRY,
            message="Trade entered",
            details={"price": 0.55, "shares": 100},
            market_id="market-123",
        )

        assert event.details["price"] == 0.55
        assert event.details["shares"] == 100
        assert event.market_id == "market-123"

    @pytest.mark.asyncio
    async def test_log_state_change(self, audit_trail):
        """Test logging state change."""
        event = await audit_trail.log_state_change(
            from_state="running",
            to_state="paused",
            reason="user_request",
        )

        assert event.event_type == AuditEventType.STATE_CHANGE
        assert event.details["from_state"] == "running"
        assert event.details["to_state"] == "paused"

    @pytest.mark.asyncio
    async def test_log_trade_entry(self, audit_trail):
        """Test logging trade entry."""
        event = await audit_trail.log_trade_entry(
            market_id="market-123",
            outcome="Yes",
            price=0.55,
            shares=100,
            size_usd=55.0,
            strategy="news_alpha",
        )

        assert event.event_type == AuditEventType.TRADE_ENTRY
        assert event.market_id == "market-123"
        assert event.details["outcome"] == "Yes"
        assert event.details["price"] == 0.55

    @pytest.mark.asyncio
    async def test_log_trade_exit_profit(self, audit_trail):
        """Test logging profitable trade exit."""
        event = await audit_trail.log_trade_exit(
            market_id="market-123",
            outcome="Yes",
            entry_price=0.55,
            exit_price=0.70,
            pnl=15.0,
            reason="take_profit",
        )

        assert event.event_type == AuditEventType.TRADE_EXIT
        assert event.severity == AuditSeverity.INFO  # Profitable
        assert event.details["pnl"] == 15.0

    @pytest.mark.asyncio
    async def test_log_trade_exit_loss(self, audit_trail):
        """Test logging losing trade exit."""
        event = await audit_trail.log_trade_exit(
            market_id="market-123",
            outcome="Yes",
            entry_price=0.55,
            exit_price=0.45,
            pnl=-10.0,
            reason="stop_loss",
        )

        assert event.severity == AuditSeverity.WARNING  # Loss

    @pytest.mark.asyncio
    async def test_log_api_error(self, audit_trail):
        """Test logging API error."""
        event = await audit_trail.log_api_error(
            api_name="clob",
            error="Connection timeout",
        )

        assert event.event_type == AuditEventType.API_ERROR
        assert event.severity == AuditSeverity.ERROR
        assert event.details["api_name"] == "clob"

    @pytest.mark.asyncio
    async def test_log_ai_decision(self, audit_trail):
        """Test logging AI decision."""
        event = await audit_trail.log_ai_decision(
            market_id="market-123",
            decision="yes",
            confidence=0.85,
            reason="Strong news catalyst",
        )

        assert event.event_type == AuditEventType.AI_DECISION
        assert event.details["confidence"] == 0.85

    @pytest.mark.asyncio
    async def test_get_recent_events(self, audit_trail):
        """Test getting recent events."""
        # Log multiple events
        await audit_trail.log_event(AuditEventType.STARTUP, "Startup")
        await audit_trail.log_event(AuditEventType.STATE_CHANGE, "State 1")
        await audit_trail.log_event(AuditEventType.STATE_CHANGE, "State 2")

        events = audit_trail.get_recent_events(limit=2)

        assert len(events) == 2
        # Most recent first
        assert events[0].message == "State 2"
        assert events[1].message == "State 1"

    @pytest.mark.asyncio
    async def test_get_recent_events_filter_type(self, audit_trail):
        """Test filtering events by type."""
        await audit_trail.log_event(AuditEventType.STARTUP, "Startup")
        await audit_trail.log_event(AuditEventType.STATE_CHANGE, "State change")
        await audit_trail.log_event(AuditEventType.TRADE_ENTRY, "Trade")

        events = audit_trail.get_recent_events(
            event_type=AuditEventType.STATE_CHANGE
        )

        assert len(events) == 1
        assert events[0].event_type == AuditEventType.STATE_CHANGE

    @pytest.mark.asyncio
    async def test_get_recent_events_filter_severity(self, audit_trail):
        """Test filtering events by severity."""
        await audit_trail.log_event(
            AuditEventType.STATE_CHANGE, "Info", AuditSeverity.INFO
        )
        await audit_trail.log_event(
            AuditEventType.API_ERROR, "Error", AuditSeverity.ERROR
        )

        events = audit_trail.get_recent_events(severity=AuditSeverity.ERROR)

        assert len(events) == 1
        assert events[0].severity == AuditSeverity.ERROR

    @pytest.mark.asyncio
    async def test_get_events_by_market(self, audit_trail):
        """Test getting events for specific market."""
        await audit_trail.log_event(
            AuditEventType.TRADE_ENTRY, "Trade 1", market_id="market-1"
        )
        await audit_trail.log_event(
            AuditEventType.TRADE_ENTRY, "Trade 2", market_id="market-2"
        )
        await audit_trail.log_event(
            AuditEventType.TRADE_EXIT, "Exit", market_id="market-1"
        )

        events = audit_trail.get_events_by_market("market-1")

        assert len(events) == 2
        assert all(e.market_id == "market-1" for e in events)

    @pytest.mark.asyncio
    async def test_get_stats(self, audit_trail):
        """Test getting audit statistics."""
        await audit_trail.log_event(AuditEventType.STARTUP, "Startup")
        await audit_trail.log_event(
            AuditEventType.API_ERROR, "Error", AuditSeverity.ERROR
        )
        await audit_trail.log_event(
            AuditEventType.API_ERROR, "Error 2", AuditSeverity.ERROR
        )

        stats = audit_trail.get_stats()

        assert stats["total_events"] == 3
        assert stats["by_type"]["startup"] == 1
        assert stats["by_type"]["api_error"] == 2
        assert stats["by_severity"]["info"] == 1
        assert stats["by_severity"]["error"] == 2

    @pytest.mark.asyncio
    async def test_event_limit(self, audit_trail):
        """Test events are trimmed to max limit."""
        audit_trail.MAX_EVENTS = 5

        for i in range(10):
            await audit_trail.log_event(AuditEventType.STATE_CHANGE, f"Event {i}")

        assert len(audit_trail._events) == 5
        # Should have most recent events
        assert audit_trail._events[-1].message == "Event 9"

    @pytest.mark.asyncio
    async def test_export_events(self, audit_trail):
        """Test exporting events."""
        await audit_trail.log_event(AuditEventType.STARTUP, "Startup")
        await audit_trail.log_event(AuditEventType.STATE_CHANGE, "State")

        exported = audit_trail.export_events()

        assert len(exported) == 2
        assert all(isinstance(e, dict) for e in exported)
        assert exported[0]["event_type"] == "startup"
