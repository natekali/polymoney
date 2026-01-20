"""Bot state management with Redis persistence.

Implements Epic 2: Bot State & Lifecycle Control
- Story 2.1: State Machine Core with defined states and transitions
- Story 2.2: Persist State to Redis
- Story 2.3: Restore State on Startup
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable, Coroutine

import structlog

if TYPE_CHECKING:
    from bot.config import Settings
    from bot.utils.redis_cache import RedisCache

logger = structlog.get_logger()

# Redis keys for state persistence
STATE_KEY = "bot:state:current"
STATE_HISTORY_KEY = "bot:state:history"


class BotState(Enum):
    """Bot operational states."""

    INITIALIZING = "initializing"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPING = "stopping"
    STOPPED = "stopped"
    ERROR = "error"


# Valid state transitions
VALID_TRANSITIONS: dict[BotState, set[BotState]] = {
    BotState.INITIALIZING: {BotState.RUNNING, BotState.ERROR, BotState.STOPPED},
    BotState.RUNNING: {BotState.PAUSED, BotState.STOPPING, BotState.ERROR},
    BotState.PAUSED: {BotState.RUNNING, BotState.STOPPING, BotState.ERROR},
    BotState.STOPPING: {BotState.STOPPED, BotState.ERROR},
    BotState.STOPPED: set(),  # Terminal state - no transitions out
    BotState.ERROR: {BotState.INITIALIZING, BotState.STOPPED},  # Can recover or stop
}


class InvalidTransitionError(Exception):
    """Raised when an invalid state transition is attempted."""

    pass


@dataclass
class StateTransition:
    """Record of a state transition."""

    from_state: BotState
    to_state: BotState
    reason: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "reason": self.reason,
            "timestamp": self.timestamp.isoformat(),
        }


@dataclass
class StateMachineState:
    """Persisted state for the StateMachine."""

    current_state: BotState = BotState.INITIALIZING
    previous_state: BotState | None = None
    state_entered_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    transition_reason: str = "initial"
    error_message: str | None = None
    pause_reason: str | None = None
    transition_count: int = 0

    # Position tracking for persistence
    open_positions: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for Redis persistence."""
        return {
            "current_state": self.current_state.value,
            "previous_state": self.previous_state.value if self.previous_state else None,
            "state_entered_at": self.state_entered_at.isoformat(),
            "transition_reason": self.transition_reason,
            "error_message": self.error_message,
            "pause_reason": self.pause_reason,
            "transition_count": self.transition_count,
            "open_positions": self.open_positions,
            "saved_at": datetime.now(timezone.utc).isoformat(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StateMachineState:
        """Create from dictionary (Redis load)."""
        return cls(
            current_state=BotState(data.get("current_state", "initializing")),
            previous_state=(
                BotState(data["previous_state"])
                if data.get("previous_state")
                else None
            ),
            state_entered_at=datetime.fromisoformat(data["state_entered_at"])
            if data.get("state_entered_at")
            else datetime.now(timezone.utc),
            transition_reason=data.get("transition_reason", "restored"),
            error_message=data.get("error_message"),
            pause_reason=data.get("pause_reason"),
            transition_count=data.get("transition_count", 0),
            open_positions=data.get("open_positions", {}),
        )


class StateMachine:
    """Bot state management with persistence.

    Manages the bot's operational state with:
    - Defined states and valid transitions
    - Redis persistence for crash recovery
    - Callback support for state change notifications
    - Position tracking for state persistence
    """

    def __init__(self, settings: Settings) -> None:
        """Initialize StateMachine.

        Args:
            settings: Bot settings
        """
        self.settings = settings
        self.state = StateMachineState()
        self._redis: RedisCache | None = None
        self._transition_callbacks: list[
            Callable[[BotState, BotState, str], Coroutine[Any, Any, None]]
        ] = []
        self._lock = asyncio.Lock()

    def set_redis(self, redis_cache: RedisCache) -> None:
        """Set Redis cache for persistence.

        Args:
            redis_cache: RedisCache instance
        """
        self._redis = redis_cache

    def register_transition_callback(
        self,
        callback: Callable[[BotState, BotState, str], Coroutine[Any, Any, None]],
    ) -> None:
        """Register a callback for state transitions.

        Args:
            callback: Async function(from_state, to_state, reason)
        """
        self._transition_callbacks.append(callback)

    def get_state(self) -> BotState:
        """Get current bot state.

        Returns:
            Current BotState
        """
        return self.state.current_state

    def get_state_info(self) -> dict[str, Any]:
        """Get detailed state information.

        Returns:
            Dict with state details
        """
        return {
            "state": self.state.current_state.value,
            "previous_state": (
                self.state.previous_state.value if self.state.previous_state else None
            ),
            "entered_at": self.state.state_entered_at.isoformat(),
            "duration_seconds": (
                datetime.now(timezone.utc) - self.state.state_entered_at
            ).total_seconds(),
            "reason": self.state.transition_reason,
            "error": self.state.error_message,
            "pause_reason": self.state.pause_reason,
            "transition_count": self.state.transition_count,
            "open_positions_count": len(self.state.open_positions),
        }

    def is_running(self) -> bool:
        """Check if bot is in running state."""
        return self.state.current_state == BotState.RUNNING

    def is_paused(self) -> bool:
        """Check if bot is paused."""
        return self.state.current_state == BotState.PAUSED

    def is_stopped(self) -> bool:
        """Check if bot is stopped."""
        return self.state.current_state in (BotState.STOPPED, BotState.STOPPING)

    def can_trade(self) -> bool:
        """Check if bot can execute trades.

        Returns:
            True if in a state that allows trading
        """
        return self.state.current_state == BotState.RUNNING

    async def transition_to(
        self,
        new_state: BotState,
        reason: str,
        error_message: str | None = None,
    ) -> bool:
        """Transition to a new state.

        Args:
            new_state: Target state
            reason: Reason for transition
            error_message: Error message if transitioning to ERROR state

        Returns:
            True if transition was successful

        Raises:
            InvalidTransitionError: If transition is not valid
        """
        async with self._lock:
            current = self.state.current_state

            # Check if transition is valid
            if new_state not in VALID_TRANSITIONS.get(current, set()):
                raise InvalidTransitionError(
                    f"Invalid transition from {current.value} to {new_state.value}"
                )

            # Perform transition
            old_state = current
            self.state.previous_state = old_state
            self.state.current_state = new_state
            self.state.state_entered_at = datetime.now(timezone.utc)
            self.state.transition_reason = reason
            self.state.transition_count += 1

            if new_state == BotState.ERROR:
                self.state.error_message = error_message
            elif new_state == BotState.PAUSED:
                self.state.pause_reason = reason
            else:
                self.state.error_message = None

            logger.info(
                "State transition",
                from_state=old_state.value,
                to_state=new_state.value,
                reason=reason,
            )

            # Persist to Redis
            await self._persist_state()

            # Notify callbacks
            for callback in self._transition_callbacks:
                try:
                    await callback(old_state, new_state, reason)
                except Exception as e:
                    logger.warning("Transition callback failed", error=str(e))

            return True

    async def start(self) -> None:
        """Transition from INITIALIZING to RUNNING."""
        await self.transition_to(BotState.RUNNING, "startup_complete")

    async def pause(self, reason: str = "manual_pause") -> None:
        """Pause the bot.

        Args:
            reason: Reason for pausing
        """
        if self.state.current_state == BotState.RUNNING:
            await self.transition_to(BotState.PAUSED, reason)

    async def resume(self) -> None:
        """Resume from paused state."""
        if self.state.current_state == BotState.PAUSED:
            await self.transition_to(BotState.RUNNING, "manual_resume")

    async def stop(self, reason: str = "shutdown_requested") -> None:
        """Begin graceful shutdown.

        Args:
            reason: Reason for stopping
        """
        if self.state.current_state in (BotState.RUNNING, BotState.PAUSED):
            await self.transition_to(BotState.STOPPING, reason)

    async def complete_shutdown(self) -> None:
        """Complete the shutdown process."""
        if self.state.current_state == BotState.STOPPING:
            await self.transition_to(BotState.STOPPED, "shutdown_complete")

    async def error(self, error_message: str) -> None:
        """Transition to error state.

        Args:
            error_message: Description of the error
        """
        try:
            await self.transition_to(
                BotState.ERROR,
                "error_occurred",
                error_message=error_message,
            )
        except InvalidTransitionError:
            # Already in a state that can't transition to ERROR
            logger.warning(
                "Cannot transition to error state",
                current_state=self.state.current_state.value,
                error=error_message,
            )

    # ==================== Position Tracking ====================

    def track_position(self, market_id: str, position_data: dict[str, Any]) -> None:
        """Track an open position for persistence.

        Args:
            market_id: Market identifier
            position_data: Position data to persist
        """
        self.state.open_positions[market_id] = position_data
        # Schedule async persist
        asyncio.create_task(self._persist_state())

    def remove_position(self, market_id: str) -> None:
        """Remove a closed position from tracking.

        Args:
            market_id: Market identifier
        """
        if market_id in self.state.open_positions:
            del self.state.open_positions[market_id]
            asyncio.create_task(self._persist_state())

    def get_tracked_positions(self) -> dict[str, Any]:
        """Get all tracked positions.

        Returns:
            Dict of market_id -> position_data
        """
        return self.state.open_positions.copy()

    # ==================== Persistence ====================

    async def _persist_state(self) -> None:
        """Persist current state to Redis."""
        if not self._redis:
            return

        try:
            state_data = self.state.to_dict()
            await self._redis.set_state(STATE_KEY, json.dumps(state_data))
            logger.debug("State persisted to Redis")
        except Exception as e:
            logger.warning("Failed to persist state", error=str(e))

    async def restore_state(self) -> bool:
        """Restore state from Redis.

        Returns:
            True if state was restored, False if starting fresh
        """
        if not self._redis:
            return False

        try:
            state_json = await self._redis.get_state(STATE_KEY)
            if not state_json:
                logger.info("No previous state found, starting fresh")
                return False

            state_data = json.loads(state_json)
            self.state = StateMachineState.from_dict(state_data)

            # Don't restore to STOPPING or STOPPED - restart cleanly
            if self.state.current_state in (BotState.STOPPING, BotState.STOPPED):
                logger.info(
                    "Previous state was stopped, starting fresh",
                    previous_state=self.state.current_state.value,
                )
                self.state = StateMachineState()
                return False

            # If was running, restore to RUNNING
            # If was paused, restore to PAUSED
            # If was ERROR, restart fresh
            if self.state.current_state == BotState.ERROR:
                logger.info("Previous state was error, starting fresh")
                self.state = StateMachineState()
                return False

            logger.info(
                "State restored from Redis",
                state=self.state.current_state.value,
                positions=len(self.state.open_positions),
                saved_at=state_data.get("saved_at"),
            )

            return True

        except Exception as e:
            logger.warning("Failed to restore state", error=str(e))
            return False

    async def clear_state(self) -> None:
        """Clear persisted state from Redis."""
        if not self._redis:
            return

        try:
            # Use the underlying client directly
            if hasattr(self._redis, '_client') and self._redis._client:
                await self._redis._client.delete(STATE_KEY)
            logger.info("Persisted state cleared")
        except Exception as e:
            logger.warning("Failed to clear state", error=str(e))
