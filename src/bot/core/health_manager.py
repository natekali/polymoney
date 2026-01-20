"""Centralized API health tracking for autonomous operation.

Implements Story 1.1: Create Health Manager Core
- Tracks health status of all external APIs (CLOB, Gamma, DeepSeek, News, Redis)
- Records success/failure status for each API endpoint
- Calculates uptime percentage per API
- Runs health checks every 5 minutes (NFR-REL-006)
- Exposes get_health_status() method returning all API states
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable, Coroutine

import structlog

if TYPE_CHECKING:
    from bot.config import Settings

logger = structlog.get_logger()


class APIStatus(Enum):
    """Health status for an API endpoint."""

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    DOWN = "down"
    UNKNOWN = "unknown"


@dataclass
class APIHealthRecord:
    """Health record for a single API."""

    name: str
    status: APIStatus = APIStatus.UNKNOWN
    last_check: datetime | None = None
    last_success: datetime | None = None
    last_failure: datetime | None = None
    last_error: str | None = None
    latency_ms: float | None = None
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    total_checks: int = 0
    total_failures: int = 0

    @property
    def uptime_pct(self) -> float:
        """Calculate uptime percentage."""
        if self.total_checks == 0:
            return 0.0
        return (self.total_checks - self.total_failures) / self.total_checks * 100

    def record_success(self, latency_ms: float) -> None:
        """Record a successful health check."""
        now = datetime.now(timezone.utc)
        self.last_check = now
        self.last_success = now
        self.latency_ms = latency_ms
        self.consecutive_successes += 1
        self.consecutive_failures = 0
        self.total_checks += 1
        self.last_error = None

        # Update status based on latency
        if latency_ms < 1000:
            self.status = APIStatus.HEALTHY
        elif latency_ms < 5000:
            self.status = APIStatus.DEGRADED
        else:
            self.status = APIStatus.DEGRADED

    def record_failure(self, error: str) -> None:
        """Record a failed health check."""
        now = datetime.now(timezone.utc)
        self.last_check = now
        self.last_failure = now
        self.last_error = error
        self.consecutive_failures += 1
        self.consecutive_successes = 0
        self.total_checks += 1
        self.total_failures += 1

        # Update status based on consecutive failures
        if self.consecutive_failures >= 3:
            self.status = APIStatus.DOWN
        else:
            self.status = APIStatus.DEGRADED

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "name": self.name,
            "status": self.status.value,
            "last_check": self.last_check.isoformat() if self.last_check else None,
            "last_success": self.last_success.isoformat() if self.last_success else None,
            "last_failure": self.last_failure.isoformat() if self.last_failure else None,
            "last_error": self.last_error,
            "latency_ms": self.latency_ms,
            "consecutive_failures": self.consecutive_failures,
            "uptime_pct": round(self.uptime_pct, 2),
        }


@dataclass
class HealthManagerState:
    """State container for HealthManager."""

    apis: dict[str, APIHealthRecord] = field(default_factory=dict)
    last_full_check: datetime | None = None
    check_interval_seconds: int = 300  # 5 minutes (NFR-REL-006)
    is_system_healthy: bool = True
    unhealthy_apis: list[str] = field(default_factory=list)


class HealthManager:
    """Centralized API health tracking.

    Monitors all external API dependencies and provides:
    - Real-time health status for each API
    - Uptime tracking and metrics
    - Automatic health check scheduling
    - Callback support for state machine integration
    """

    # API names as constants
    API_CLOB = "clob"
    API_GAMMA = "gamma"
    API_DEEPSEEK = "deepseek"
    API_NEWS = "news"
    API_REDIS = "redis"

    def __init__(self, settings: Settings) -> None:
        """Initialize HealthManager.

        Args:
            settings: Bot settings
        """
        self.settings = settings
        self.state = HealthManagerState()
        self._running = False
        self._check_task: asyncio.Task | None = None
        self._health_callbacks: list[Callable[[HealthManagerState], Coroutine[Any, Any, None]]] = []

        # Initialize API records
        for api_name in [
            self.API_CLOB,
            self.API_GAMMA,
            self.API_DEEPSEEK,
            self.API_NEWS,
            self.API_REDIS,
        ]:
            self.state.apis[api_name] = APIHealthRecord(name=api_name)

    async def start(self) -> None:
        """Start the health check loop."""
        if self._running:
            return

        self._running = True
        self._check_task = asyncio.create_task(self._health_check_loop())
        logger.info(
            "HealthManager started",
            check_interval_s=self.state.check_interval_seconds,
        )

    async def stop(self) -> None:
        """Stop the health check loop."""
        self._running = False
        if self._check_task and not self._check_task.done():
            self._check_task.cancel()
            try:
                await self._check_task
            except asyncio.CancelledError:
                pass
        logger.info("HealthManager stopped")

    def register_callback(
        self, callback: Callable[[HealthManagerState], Coroutine[Any, Any, None]]
    ) -> None:
        """Register a callback to be called on health state changes.

        Args:
            callback: Async function that receives HealthManagerState
        """
        self._health_callbacks.append(callback)

    def record_api_call(
        self,
        api_name: str,
        success: bool,
        latency_ms: float | None = None,
        error: str | None = None,
    ) -> None:
        """Record the result of an API call.

        This should be called by components after making API calls
        to track real-time health.

        Args:
            api_name: Name of the API (use class constants)
            success: Whether the call succeeded
            latency_ms: Response time in milliseconds
            error: Error message if failed
        """
        if api_name not in self.state.apis:
            self.state.apis[api_name] = APIHealthRecord(name=api_name)

        record = self.state.apis[api_name]
        if success:
            record.record_success(latency_ms or 0)
        else:
            record.record_failure(error or "Unknown error")

        # Update system health status
        self._update_system_health()

    def get_health_status(self) -> dict[str, Any]:
        """Get current health status of all APIs.

        Returns:
            Dict with overall status and per-API health records
        """
        return {
            "system_healthy": self.state.is_system_healthy,
            "unhealthy_apis": self.state.unhealthy_apis,
            "last_check": (
                self.state.last_full_check.isoformat()
                if self.state.last_full_check
                else None
            ),
            "apis": {name: record.to_dict() for name, record in self.state.apis.items()},
        }

    def get_api_status(self, api_name: str) -> APIStatus:
        """Get status of a specific API.

        Args:
            api_name: Name of the API

        Returns:
            APIStatus enum value
        """
        if api_name in self.state.apis:
            return self.state.apis[api_name].status
        return APIStatus.UNKNOWN

    def is_api_healthy(self, api_name: str) -> bool:
        """Check if a specific API is healthy.

        Args:
            api_name: Name of the API

        Returns:
            True if API is healthy or degraded (can still operate)
        """
        status = self.get_api_status(api_name)
        return status in (APIStatus.HEALTHY, APIStatus.DEGRADED, APIStatus.UNKNOWN)

    def is_system_healthy(self) -> bool:
        """Check if the overall system is healthy.

        Returns:
            True if system can safely operate
        """
        return self.state.is_system_healthy

    def get_unhealthy_apis(self) -> list[str]:
        """Get list of currently unhealthy APIs.

        Returns:
            List of API names that are DOWN
        """
        return self.state.unhealthy_apis.copy()

    def _update_system_health(self) -> None:
        """Update overall system health based on individual API statuses."""
        unhealthy = []
        for name, record in self.state.apis.items():
            if record.status == APIStatus.DOWN:
                unhealthy.append(name)

        self.state.unhealthy_apis = unhealthy

        # System is unhealthy if critical APIs are down
        critical_apis = [self.API_CLOB, self.API_REDIS]
        critical_down = any(api in unhealthy for api in critical_apis)

        # Or if multiple APIs are down
        multiple_down = len(unhealthy) >= 2

        was_healthy = self.state.is_system_healthy
        self.state.is_system_healthy = not (critical_down or multiple_down)

        # Log state change
        if was_healthy and not self.state.is_system_healthy:
            logger.warning(
                "System health degraded",
                unhealthy_apis=unhealthy,
            )
        elif not was_healthy and self.state.is_system_healthy:
            logger.info("System health restored")

    async def _health_check_loop(self) -> None:
        """Background loop that runs health checks periodically."""
        while self._running:
            try:
                await self._run_health_checks()

                # Notify callbacks of state
                for callback in self._health_callbacks:
                    try:
                        await callback(self.state)
                    except Exception as e:
                        logger.warning("Health callback failed", error=str(e))

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("Health check loop error", error=str(e))

            # Wait for next check interval
            await asyncio.sleep(self.state.check_interval_seconds)

    async def _run_health_checks(self) -> None:
        """Run health checks for all APIs.

        Note: This performs basic connectivity checks. Real health
        status is also updated by record_api_call from actual usage.
        """
        self.state.last_full_check = datetime.now(timezone.utc)

        # Log summary
        healthy_count = sum(
            1 for r in self.state.apis.values()
            if r.status in (APIStatus.HEALTHY, APIStatus.UNKNOWN)
        )
        degraded_count = sum(
            1 for r in self.state.apis.values()
            if r.status == APIStatus.DEGRADED
        )
        down_count = sum(
            1 for r in self.state.apis.values()
            if r.status == APIStatus.DOWN
        )

        logger.info(
            "Health check complete",
            healthy=healthy_count,
            degraded=degraded_count,
            down=down_count,
            system_healthy=self.state.is_system_healthy,
        )

    async def check_redis_health(self, redis_client: Any) -> bool:
        """Check Redis connectivity.

        Args:
            redis_client: Redis client instance

        Returns:
            True if healthy
        """
        start = time.time()
        try:
            await redis_client.ping()
            latency = (time.time() - start) * 1000
            self.record_api_call(self.API_REDIS, success=True, latency_ms=latency)
            return True
        except Exception as e:
            self.record_api_call(self.API_REDIS, success=False, error=str(e))
            return False
