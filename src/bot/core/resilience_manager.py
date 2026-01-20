"""Resilience management for autonomous bot operation.

Implements Epic 1: System Foundation & Reliability
- Story 1.4: Auto-Reconnection Logic
- Story 1.6: Auto-Pause on Errors
- Story 1.7: Auto-Resume on Recovery
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable, Coroutine

import structlog

if TYPE_CHECKING:
    from bot.config import Settings
    from bot.core.health_manager import HealthManager
    from bot.core.state_machine import StateMachine

logger = structlog.get_logger()


class ResilienceAction(Enum):
    """Actions the resilience manager can take."""

    NONE = "none"
    RECONNECT = "reconnect"
    PAUSE = "pause"
    RESUME = "resume"
    ALERT = "alert"


@dataclass
class ReconnectionState:
    """State for reconnection attempts."""

    api_name: str
    attempt_count: int = 0
    max_attempts: int = 5
    last_attempt: datetime | None = None
    backoff_seconds: float = 5.0
    max_backoff_seconds: float = 300.0  # 5 minutes
    connected: bool = False

    def next_backoff(self) -> float:
        """Calculate next backoff delay with exponential increase."""
        delay = self.backoff_seconds * (2 ** self.attempt_count)
        return min(delay, self.max_backoff_seconds)

    def record_attempt(self, success: bool) -> None:
        """Record a reconnection attempt."""
        self.last_attempt = datetime.now(timezone.utc)
        if success:
            self.attempt_count = 0
            self.connected = True
        else:
            self.attempt_count += 1
            self.connected = False

    def should_retry(self) -> bool:
        """Check if we should retry reconnection."""
        return self.attempt_count < self.max_attempts and not self.connected

    def reset(self) -> None:
        """Reset reconnection state."""
        self.attempt_count = 0
        self.connected = True


@dataclass
class PauseState:
    """State for auto-pause management."""

    paused: bool = False
    pause_reason: str = ""
    pause_time: datetime | None = None
    consecutive_errors: int = 0
    error_threshold: int = 3  # Pause after 3 consecutive errors
    last_error: str = ""
    last_error_time: datetime | None = None

    def record_error(self, error: str) -> bool:
        """Record an error and return True if should pause.

        Args:
            error: Error message

        Returns:
            True if error threshold reached and should pause
        """
        now = datetime.now(timezone.utc)

        # Reset counter if last error was more than 5 minutes ago
        if self.last_error_time and (now - self.last_error_time) > timedelta(minutes=5):
            self.consecutive_errors = 0

        self.consecutive_errors += 1
        self.last_error = error
        self.last_error_time = now

        return self.consecutive_errors >= self.error_threshold

    def record_success(self) -> None:
        """Record a successful operation, resetting error counter."""
        self.consecutive_errors = 0

    def trigger_pause(self, reason: str) -> None:
        """Trigger pause state."""
        self.paused = True
        self.pause_reason = reason
        self.pause_time = datetime.now(timezone.utc)

    def clear_pause(self) -> None:
        """Clear pause state."""
        self.paused = False
        self.pause_reason = ""
        self.pause_time = None


@dataclass
class ResilienceState:
    """Overall resilience state."""

    reconnection_states: dict[str, ReconnectionState] = field(default_factory=dict)
    pause_state: PauseState = field(default_factory=PauseState)
    last_health_check: datetime | None = None
    recovery_in_progress: bool = False
    total_reconnections: int = 0
    total_auto_pauses: int = 0
    total_auto_resumes: int = 0


class ResilienceManager:
    """Manages bot resilience with auto-reconnection, pause, and resume.

    Provides:
    - Automatic reconnection to failed APIs with exponential backoff
    - Auto-pause when error threshold is reached
    - Auto-resume when system recovers
    - Integration with HealthManager and StateMachine
    """

    # APIs that support reconnection
    RECONNECTABLE_APIS = ["clob", "gamma", "redis", "deepseek", "news"]

    # Check interval for recovery (seconds)
    RECOVERY_CHECK_INTERVAL = 30

    def __init__(self, settings: Settings) -> None:
        """Initialize ResilienceManager.

        Args:
            settings: Bot settings
        """
        self.settings = settings
        self.state = ResilienceState()
        self._running = False
        self._recovery_task: asyncio.Task | None = None

        # External components
        self._health_manager: HealthManager | None = None
        self._state_machine: StateMachine | None = None

        # Reconnection handlers
        self._reconnect_handlers: dict[
            str, Callable[[], Coroutine[Any, Any, bool]]
        ] = {}

        # Alert callback
        self._alert_callback: Callable[[str, str], Coroutine[Any, Any, None]] | None = None

        # Initialize reconnection states
        for api in self.RECONNECTABLE_APIS:
            self.state.reconnection_states[api] = ReconnectionState(api_name=api)

    def set_health_manager(self, health_manager: HealthManager) -> None:
        """Set health manager for monitoring.

        Args:
            health_manager: HealthManager instance
        """
        self._health_manager = health_manager

    def set_state_machine(self, state_machine: StateMachine) -> None:
        """Set state machine for pause/resume control.

        Args:
            state_machine: StateMachine instance
        """
        self._state_machine = state_machine

    def register_reconnect_handler(
        self,
        api_name: str,
        handler: Callable[[], Coroutine[Any, Any, bool]],
    ) -> None:
        """Register a reconnection handler for an API.

        Args:
            api_name: Name of the API
            handler: Async function that returns True if reconnection succeeds
        """
        self._reconnect_handlers[api_name] = handler
        logger.debug("Reconnect handler registered", api=api_name)

    def register_alert_callback(
        self,
        callback: Callable[[str, str], Coroutine[Any, Any, None]],
    ) -> None:
        """Register callback for alerts.

        Args:
            callback: Async function(level, message)
        """
        self._alert_callback = callback

    async def start(self) -> None:
        """Start the resilience manager."""
        if self._running:
            return

        self._running = True
        self._recovery_task = asyncio.create_task(self._recovery_loop())
        logger.info(
            "ResilienceManager started",
            check_interval=self.RECOVERY_CHECK_INTERVAL,
        )

    async def stop(self) -> None:
        """Stop the resilience manager."""
        self._running = False
        if self._recovery_task and not self._recovery_task.done():
            self._recovery_task.cancel()
            try:
                await self._recovery_task
            except asyncio.CancelledError:
                pass
        logger.info("ResilienceManager stopped")

    async def handle_api_failure(self, api_name: str, error: str) -> ResilienceAction:
        """Handle an API failure.

        Args:
            api_name: Name of the failed API
            error: Error message

        Returns:
            Action taken in response
        """
        logger.warning("API failure detected", api=api_name, error=error)

        # Update reconnection state
        if api_name in self.state.reconnection_states:
            recon_state = self.state.reconnection_states[api_name]
            recon_state.record_attempt(success=False)

        # Check if we should pause
        should_pause = self.state.pause_state.record_error(error)

        if should_pause and not self.state.pause_state.paused:
            await self._trigger_auto_pause(
                f"Error threshold reached: {error}"
            )
            return ResilienceAction.PAUSE

        # Attempt reconnection
        if api_name in self._reconnect_handlers:
            asyncio.create_task(self._attempt_reconnection(api_name))
            return ResilienceAction.RECONNECT

        return ResilienceAction.ALERT

    async def handle_api_success(self, api_name: str) -> None:
        """Handle successful API operation.

        Args:
            api_name: Name of the API
        """
        # Reset reconnection state
        if api_name in self.state.reconnection_states:
            self.state.reconnection_states[api_name].reset()

        # Record success for pause state
        self.state.pause_state.record_success()

    async def _trigger_auto_pause(self, reason: str) -> None:
        """Trigger automatic pause.

        Args:
            reason: Reason for pausing
        """
        self.state.pause_state.trigger_pause(reason)
        self.state.total_auto_pauses += 1

        logger.warning(
            "Auto-pause triggered",
            reason=reason,
            total_pauses=self.state.total_auto_pauses,
        )

        # Pause state machine if available
        if self._state_machine and self._state_machine.is_running():
            await self._state_machine.pause(f"auto_pause: {reason}")

        # Send alert
        if self._alert_callback:
            await self._alert_callback(
                "warning",
                f"🚨 Bot auto-paused: {reason}",
            )

    async def _trigger_auto_resume(self, reason: str) -> None:
        """Trigger automatic resume.

        Args:
            reason: Reason for resuming
        """
        self.state.pause_state.clear_pause()
        self.state.total_auto_resumes += 1

        logger.info(
            "Auto-resume triggered",
            reason=reason,
            total_resumes=self.state.total_auto_resumes,
        )

        # Resume state machine if available
        if self._state_machine and self._state_machine.is_paused():
            await self._state_machine.resume()

        # Send alert
        if self._alert_callback:
            await self._alert_callback(
                "info",
                f"✅ Bot auto-resumed: {reason}",
            )

    async def _attempt_reconnection(self, api_name: str) -> bool:
        """Attempt to reconnect to an API.

        Args:
            api_name: Name of the API to reconnect

        Returns:
            True if reconnection successful
        """
        if api_name not in self._reconnect_handlers:
            return False

        recon_state = self.state.reconnection_states.get(api_name)
        if not recon_state or not recon_state.should_retry():
            return False

        # Calculate backoff
        backoff = recon_state.next_backoff()
        logger.info(
            "Attempting reconnection",
            api=api_name,
            attempt=recon_state.attempt_count + 1,
            max_attempts=recon_state.max_attempts,
            backoff_seconds=backoff,
        )

        # Wait for backoff
        await asyncio.sleep(backoff)

        # Attempt reconnection
        try:
            handler = self._reconnect_handlers[api_name]
            success = await handler()

            recon_state.record_attempt(success)

            if success:
                self.state.total_reconnections += 1
                logger.info(
                    "Reconnection successful",
                    api=api_name,
                    total_reconnections=self.state.total_reconnections,
                )

                # Update health manager if available
                if self._health_manager:
                    self._health_manager.record_api_call(
                        api_name, success=True, latency_ms=0
                    )

                return True
            else:
                logger.warning(
                    "Reconnection failed",
                    api=api_name,
                    attempts=recon_state.attempt_count,
                )
                return False

        except Exception as e:
            logger.error(
                "Reconnection error",
                api=api_name,
                error=str(e),
            )
            recon_state.record_attempt(success=False)
            return False

    async def _recovery_loop(self) -> None:
        """Background loop checking for recovery conditions."""
        while self._running:
            try:
                await self._check_recovery()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("Recovery check error", error=str(e))

            await asyncio.sleep(self.RECOVERY_CHECK_INTERVAL)

    async def _check_recovery(self) -> None:
        """Check if system has recovered and can resume."""
        self.state.last_health_check = datetime.now(timezone.utc)

        # Skip if not paused
        if not self.state.pause_state.paused:
            return

        # Skip if recovery already in progress
        if self.state.recovery_in_progress:
            return

        self.state.recovery_in_progress = True

        try:
            # Check health manager status
            if self._health_manager and self._health_manager.is_system_healthy():
                # System is healthy, check if all APIs are reconnected
                all_connected = all(
                    rs.connected or api not in self._reconnect_handlers
                    for api, rs in self.state.reconnection_states.items()
                )

                if all_connected:
                    await self._trigger_auto_resume("System health restored")

            # Attempt reconnection for failed APIs
            for api_name, recon_state in self.state.reconnection_states.items():
                if not recon_state.connected and recon_state.should_retry():
                    await self._attempt_reconnection(api_name)

        finally:
            self.state.recovery_in_progress = False

    def get_status(self) -> dict[str, Any]:
        """Get resilience manager status.

        Returns:
            Dict with current status
        """
        return {
            "running": self._running,
            "paused": self.state.pause_state.paused,
            "pause_reason": self.state.pause_state.pause_reason,
            "pause_time": (
                self.state.pause_state.pause_time.isoformat()
                if self.state.pause_state.pause_time
                else None
            ),
            "consecutive_errors": self.state.pause_state.consecutive_errors,
            "reconnection_states": {
                api: {
                    "connected": rs.connected,
                    "attempt_count": rs.attempt_count,
                    "max_attempts": rs.max_attempts,
                }
                for api, rs in self.state.reconnection_states.items()
            },
            "total_reconnections": self.state.total_reconnections,
            "total_auto_pauses": self.state.total_auto_pauses,
            "total_auto_resumes": self.state.total_auto_resumes,
            "last_health_check": (
                self.state.last_health_check.isoformat()
                if self.state.last_health_check
                else None
            ),
        }

    def is_paused(self) -> bool:
        """Check if bot is auto-paused.

        Returns:
            True if currently in auto-pause state
        """
        return self.state.pause_state.paused

    def get_stats(self) -> dict[str, Any]:
        """Get resilience statistics.

        Returns:
            Dict with statistics
        """
        return {
            "total_reconnections": self.state.total_reconnections,
            "total_auto_pauses": self.state.total_auto_pauses,
            "total_auto_resumes": self.state.total_auto_resumes,
            "current_error_count": self.state.pause_state.consecutive_errors,
            "is_paused": self.state.pause_state.paused,
        }
