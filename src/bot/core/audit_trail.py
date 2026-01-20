"""Audit trail for bot operations.

Implements Epic 2: Bot State & Lifecycle Control
- Story 2.5: Audit Trail for State Changes
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from bot.utils.redis_cache import RedisCache

logger = structlog.get_logger()


class AuditEventType(Enum):
    """Types of audit events."""

    # State changes
    STATE_CHANGE = "state_change"
    PAUSE = "pause"
    RESUME = "resume"
    SHUTDOWN = "shutdown"
    STARTUP = "startup"

    # Trading events
    TRADE_ENTRY = "trade_entry"
    TRADE_EXIT = "trade_exit"
    ORDER_PLACED = "order_placed"
    ORDER_FILLED = "order_filled"
    ORDER_CANCELLED = "order_cancelled"

    # Position events
    POSITION_OPENED = "position_opened"
    POSITION_CLOSED = "position_closed"
    POSITION_UPDATED = "position_updated"

    # Risk events
    RISK_LIMIT_HIT = "risk_limit_hit"
    DRAWDOWN_PAUSE = "drawdown_pause"
    EXPOSURE_LIMIT = "exposure_limit"

    # System events
    API_ERROR = "api_error"
    API_RECONNECT = "api_reconnect"
    AUTO_PAUSE = "auto_pause"
    AUTO_RESUME = "auto_resume"
    CONFIG_CHANGE = "config_change"

    # AI events
    AI_DECISION = "ai_decision"
    AI_ANALYSIS = "ai_analysis"


class AuditSeverity(Enum):
    """Severity levels for audit events."""

    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


@dataclass
class AuditEvent:
    """Single audit event."""

    event_type: AuditEventType
    timestamp: datetime
    severity: AuditSeverity
    message: str
    details: dict[str, Any] = field(default_factory=dict)
    market_id: str | None = None
    trade_id: str | None = None
    source: str = "bot"

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for storage."""
        return {
            "event_type": self.event_type.value,
            "timestamp": self.timestamp.isoformat(),
            "severity": self.severity.value,
            "message": self.message,
            "details": self.details,
            "market_id": self.market_id,
            "trade_id": self.trade_id,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AuditEvent:
        """Create from dictionary."""
        return cls(
            event_type=AuditEventType(data["event_type"]),
            timestamp=datetime.fromisoformat(data["timestamp"]),
            severity=AuditSeverity(data["severity"]),
            message=data["message"],
            details=data.get("details", {}),
            market_id=data.get("market_id"),
            trade_id=data.get("trade_id"),
            source=data.get("source", "bot"),
        )


class AuditTrail:
    """Audit trail for tracking all bot operations.

    Provides:
    - Event logging with severity levels
    - Redis persistence for durability
    - Query capabilities for recent events
    - Structured logging integration
    """

    # Redis keys
    AUDIT_KEY_PREFIX = "bot:audit:"
    AUDIT_LIST_KEY = "bot:audit:events"
    AUDIT_STATS_KEY = "bot:audit:stats"

    # Default retention
    MAX_EVENTS = 10000  # Keep last 10k events
    MAX_AGE_DAYS = 30  # Keep events for 30 days

    def __init__(self) -> None:
        """Initialize AuditTrail."""
        self._redis: RedisCache | None = None
        self._events: list[AuditEvent] = []
        self._stats: dict[str, int] = {
            "total_events": 0,
            "by_type": {},
            "by_severity": {},
        }

    def set_redis(self, redis_cache: RedisCache) -> None:
        """Set Redis cache for persistence.

        Args:
            redis_cache: RedisCache instance
        """
        self._redis = redis_cache

    async def log_event(
        self,
        event_type: AuditEventType,
        message: str,
        severity: AuditSeverity = AuditSeverity.INFO,
        details: dict[str, Any] | None = None,
        market_id: str | None = None,
        trade_id: str | None = None,
        source: str = "bot",
    ) -> AuditEvent:
        """Log an audit event.

        Args:
            event_type: Type of event
            message: Human-readable message
            severity: Event severity
            details: Additional details
            market_id: Related market ID
            trade_id: Related trade ID
            source: Event source

        Returns:
            Created AuditEvent
        """
        event = AuditEvent(
            event_type=event_type,
            timestamp=datetime.now(timezone.utc),
            severity=severity,
            message=message,
            details=details or {},
            market_id=market_id,
            trade_id=trade_id,
            source=source,
        )

        # Add to in-memory list
        self._events.append(event)

        # Update stats
        self._stats["total_events"] += 1
        type_key = event_type.value
        self._stats["by_type"][type_key] = self._stats["by_type"].get(type_key, 0) + 1
        sev_key = severity.value
        self._stats["by_severity"][sev_key] = self._stats["by_severity"].get(sev_key, 0) + 1

        # Trim in-memory list
        if len(self._events) > self.MAX_EVENTS:
            self._events = self._events[-self.MAX_EVENTS:]

        # Persist to Redis
        await self._persist_event(event)

        # Log to structured logger
        log_method = getattr(logger, severity.value, logger.info)
        log_method(
            f"Audit: {message}",
            event_type=event_type.value,
            market_id=market_id,
            trade_id=trade_id,
            **details or {},
        )

        return event

    # Convenience methods for common events

    async def log_state_change(
        self,
        from_state: str,
        to_state: str,
        reason: str,
    ) -> AuditEvent:
        """Log a state change event."""
        return await self.log_event(
            event_type=AuditEventType.STATE_CHANGE,
            message=f"State changed: {from_state} → {to_state}",
            severity=AuditSeverity.INFO,
            details={
                "from_state": from_state,
                "to_state": to_state,
                "reason": reason,
            },
        )

    async def log_trade_entry(
        self,
        market_id: str,
        outcome: str,
        price: float,
        shares: float,
        size_usd: float,
        strategy: str = "",
    ) -> AuditEvent:
        """Log a trade entry event."""
        return await self.log_event(
            event_type=AuditEventType.TRADE_ENTRY,
            message=f"Trade entry: {outcome} @ ${price:.3f}",
            severity=AuditSeverity.INFO,
            details={
                "outcome": outcome,
                "price": price,
                "shares": shares,
                "size_usd": size_usd,
                "strategy": strategy,
            },
            market_id=market_id,
        )

    async def log_trade_exit(
        self,
        market_id: str,
        outcome: str,
        entry_price: float,
        exit_price: float,
        pnl: float,
        reason: str,
    ) -> AuditEvent:
        """Log a trade exit event."""
        severity = AuditSeverity.INFO if pnl >= 0 else AuditSeverity.WARNING
        return await self.log_event(
            event_type=AuditEventType.TRADE_EXIT,
            message=f"Trade exit: {outcome} @ ${exit_price:.3f} (P&L: ${pnl:+.2f})",
            severity=severity,
            details={
                "outcome": outcome,
                "entry_price": entry_price,
                "exit_price": exit_price,
                "pnl": pnl,
                "reason": reason,
            },
            market_id=market_id,
        )

    async def log_risk_event(
        self,
        event_subtype: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> AuditEvent:
        """Log a risk-related event."""
        return await self.log_event(
            event_type=AuditEventType.RISK_LIMIT_HIT,
            message=message,
            severity=AuditSeverity.WARNING,
            details={"subtype": event_subtype, **(details or {})},
        )

    async def log_api_error(
        self,
        api_name: str,
        error: str,
        details: dict[str, Any] | None = None,
    ) -> AuditEvent:
        """Log an API error event."""
        return await self.log_event(
            event_type=AuditEventType.API_ERROR,
            message=f"API error ({api_name}): {error}",
            severity=AuditSeverity.ERROR,
            details={"api_name": api_name, "error": error, **(details or {})},
        )

    async def log_ai_decision(
        self,
        market_id: str,
        decision: str,
        confidence: float,
        reason: str,
    ) -> AuditEvent:
        """Log an AI decision event."""
        return await self.log_event(
            event_type=AuditEventType.AI_DECISION,
            message=f"AI decision: {decision} (confidence: {confidence:.0%})",
            severity=AuditSeverity.INFO,
            details={
                "decision": decision,
                "confidence": confidence,
                "reason": reason,
            },
            market_id=market_id,
        )

    async def log_auto_pause(self, reason: str) -> AuditEvent:
        """Log an auto-pause event."""
        return await self.log_event(
            event_type=AuditEventType.AUTO_PAUSE,
            message=f"Auto-pause triggered: {reason}",
            severity=AuditSeverity.WARNING,
            details={"reason": reason},
        )

    async def log_auto_resume(self, reason: str) -> AuditEvent:
        """Log an auto-resume event."""
        return await self.log_event(
            event_type=AuditEventType.AUTO_RESUME,
            message=f"Auto-resume triggered: {reason}",
            severity=AuditSeverity.INFO,
            details={"reason": reason},
        )

    # Query methods

    def get_recent_events(
        self,
        limit: int = 100,
        event_type: AuditEventType | None = None,
        severity: AuditSeverity | None = None,
    ) -> list[AuditEvent]:
        """Get recent audit events.

        Args:
            limit: Maximum events to return
            event_type: Filter by event type
            severity: Filter by severity

        Returns:
            List of matching events (newest first)
        """
        events = self._events.copy()

        if event_type:
            events = [e for e in events if e.event_type == event_type]

        if severity:
            events = [e for e in events if e.severity == severity]

        return events[-limit:][::-1]

    def get_events_by_market(self, market_id: str, limit: int = 50) -> list[AuditEvent]:
        """Get events for a specific market.

        Args:
            market_id: Market identifier
            limit: Maximum events to return

        Returns:
            List of events for the market
        """
        events = [e for e in self._events if e.market_id == market_id]
        return events[-limit:][::-1]

    def get_stats(self) -> dict[str, Any]:
        """Get audit statistics.

        Returns:
            Dict with statistics
        """
        return {
            "total_events": self._stats["total_events"],
            "events_in_memory": len(self._events),
            "by_type": self._stats["by_type"].copy(),
            "by_severity": self._stats["by_severity"].copy(),
        }

    # Persistence methods

    async def _persist_event(self, event: AuditEvent) -> None:
        """Persist event to Redis.

        Args:
            event: Event to persist
        """
        if not self._redis:
            return

        try:
            # Store event in list
            event_json = json.dumps(event.to_dict())
            if hasattr(self._redis, '_client') and self._redis._client:
                await self._redis._client.lpush(self.AUDIT_LIST_KEY, event_json)
                # Trim to max events
                await self._redis._client.ltrim(self.AUDIT_LIST_KEY, 0, self.MAX_EVENTS - 1)
        except Exception as e:
            logger.warning("Failed to persist audit event", error=str(e))

    async def load_from_redis(self, limit: int = 1000) -> int:
        """Load recent events from Redis.

        Args:
            limit: Maximum events to load

        Returns:
            Number of events loaded
        """
        if not self._redis:
            return 0

        try:
            if hasattr(self._redis, '_client') and self._redis._client:
                events_json = await self._redis._client.lrange(
                    self.AUDIT_LIST_KEY, 0, limit - 1
                )

                for event_json in reversed(events_json):
                    try:
                        data = json.loads(event_json)
                        event = AuditEvent.from_dict(data)
                        self._events.append(event)
                    except (json.JSONDecodeError, KeyError) as e:
                        logger.warning("Failed to parse audit event", error=str(e))

                logger.info("Loaded audit events from Redis", count=len(events_json))
                return len(events_json)

        except Exception as e:
            logger.warning("Failed to load audit events", error=str(e))

        return 0

    def export_events(
        self,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Export events as list of dictionaries.

        Args:
            start_time: Filter events after this time
            end_time: Filter events before this time

        Returns:
            List of event dictionaries
        """
        events = self._events.copy()

        if start_time:
            events = [e for e in events if e.timestamp >= start_time]

        if end_time:
            events = [e for e in events if e.timestamp <= end_time]

        return [e.to_dict() for e in events]
