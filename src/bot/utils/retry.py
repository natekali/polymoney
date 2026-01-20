"""Retry utilities with exponential backoff.

Implements Epic 1: System Foundation & Reliability
- Story 1.2: Implement Retry Logic
- Story 1.3: Configure Failover Behavior
"""

from __future__ import annotations

import asyncio
import functools
import random
from typing import Any, Callable, Coroutine, TypeVar

import structlog
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
    wait_random_exponential,
    before_sleep_log,
    after_log,
)

logger = structlog.get_logger()

T = TypeVar("T")


# Default retry configuration (NFR-REL-001)
DEFAULT_MAX_RETRIES = 3
DEFAULT_MIN_WAIT = 1  # seconds
DEFAULT_MAX_WAIT = 60  # seconds
DEFAULT_EXPONENTIAL_BASE = 2


# Retryable exceptions
RETRYABLE_EXCEPTIONS = (
    ConnectionError,
    TimeoutError,
    asyncio.TimeoutError,
    OSError,
)


def with_retry(
    max_retries: int = DEFAULT_MAX_RETRIES,
    min_wait: float = DEFAULT_MIN_WAIT,
    max_wait: float = DEFAULT_MAX_WAIT,
    retryable_exceptions: tuple = RETRYABLE_EXCEPTIONS,
) -> Callable:
    """Decorator for async functions with retry logic.

    Args:
        max_retries: Maximum number of retry attempts
        min_wait: Minimum wait time between retries (seconds)
        max_wait: Maximum wait time between retries (seconds)
        retryable_exceptions: Tuple of exception types to retry

    Returns:
        Decorated function with retry logic
    """

    def decorator(func: Callable[..., Coroutine[Any, Any, T]]) -> Callable[..., Coroutine[Any, Any, T]]:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> T:
            attempt = 0
            last_exception = None

            async for attempt_ctx in AsyncRetrying(
                stop=stop_after_attempt(max_retries + 1),
                wait=wait_exponential(multiplier=min_wait, max=max_wait),
                retry=retry_if_exception_type(retryable_exceptions),
                reraise=True,
            ):
                with attempt_ctx:
                    attempt += 1
                    if attempt > 1:
                        logger.debug(
                            "Retry attempt",
                            function=func.__name__,
                            attempt=attempt,
                            max_retries=max_retries,
                        )
                    return await func(*args, **kwargs)

            # Should not reach here, but satisfy type checker
            raise last_exception or RuntimeError("Retry exhausted")

        return wrapper

    return decorator


def with_retry_sync(
    max_retries: int = DEFAULT_MAX_RETRIES,
    min_wait: float = DEFAULT_MIN_WAIT,
    max_wait: float = DEFAULT_MAX_WAIT,
    retryable_exceptions: tuple = RETRYABLE_EXCEPTIONS,
) -> Callable:
    """Decorator for sync functions with retry logic.

    Args:
        max_retries: Maximum number of retry attempts
        min_wait: Minimum wait time between retries (seconds)
        max_wait: Maximum wait time between retries (seconds)
        retryable_exceptions: Tuple of exception types to retry

    Returns:
        Decorated function with retry logic
    """

    def decorator(func: Callable[..., T]) -> Callable[..., T]:
        @retry(
            stop=stop_after_attempt(max_retries + 1),
            wait=wait_exponential(multiplier=min_wait, max=max_wait),
            retry=retry_if_exception_type(retryable_exceptions),
            reraise=True,
        )
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            return func(*args, **kwargs)

        return wrapper

    return decorator


async def retry_async(
    coro_func: Callable[..., Coroutine[Any, Any, T]],
    *args: Any,
    max_retries: int = DEFAULT_MAX_RETRIES,
    min_wait: float = DEFAULT_MIN_WAIT,
    max_wait: float = DEFAULT_MAX_WAIT,
    retryable_exceptions: tuple = RETRYABLE_EXCEPTIONS,
    on_retry: Callable[[int, Exception], None] | None = None,
    **kwargs: Any,
) -> T:
    """Execute an async function with retry logic.

    Args:
        coro_func: Async function to execute
        *args: Positional arguments for the function
        max_retries: Maximum number of retry attempts
        min_wait: Minimum wait time between retries (seconds)
        max_wait: Maximum wait time between retries (seconds)
        retryable_exceptions: Tuple of exception types to retry
        on_retry: Optional callback(attempt, exception) called before each retry
        **kwargs: Keyword arguments for the function

    Returns:
        Result of the function

    Raises:
        The last exception if all retries fail
    """
    attempt = 0
    last_exception: Exception | None = None

    while attempt <= max_retries:
        try:
            return await coro_func(*args, **kwargs)
        except retryable_exceptions as e:
            last_exception = e
            attempt += 1

            if attempt > max_retries:
                logger.warning(
                    "Retry exhausted",
                    function=coro_func.__name__,
                    attempts=attempt,
                    error=str(e),
                )
                raise

            # Calculate exponential backoff with jitter
            wait_time = min(
                max_wait,
                min_wait * (DEFAULT_EXPONENTIAL_BASE ** (attempt - 1)) + random.uniform(0, 1),
            )

            logger.debug(
                "Retrying after error",
                function=coro_func.__name__,
                attempt=attempt,
                max_retries=max_retries,
                wait_seconds=f"{wait_time:.2f}",
                error=str(e),
            )

            if on_retry:
                on_retry(attempt, e)

            await asyncio.sleep(wait_time)

    # Should not reach here
    if last_exception:
        raise last_exception
    raise RuntimeError("Unexpected retry state")


class RetryContext:
    """Context manager for retry operations with state tracking."""

    def __init__(
        self,
        operation_name: str,
        max_retries: int = DEFAULT_MAX_RETRIES,
        min_wait: float = DEFAULT_MIN_WAIT,
        max_wait: float = DEFAULT_MAX_WAIT,
        retryable_exceptions: tuple = RETRYABLE_EXCEPTIONS,
    ) -> None:
        """Initialize RetryContext.

        Args:
            operation_name: Name for logging
            max_retries: Maximum retry attempts
            min_wait: Minimum wait time
            max_wait: Maximum wait time
            retryable_exceptions: Exceptions to retry
        """
        self.operation_name = operation_name
        self.max_retries = max_retries
        self.min_wait = min_wait
        self.max_wait = max_wait
        self.retryable_exceptions = retryable_exceptions
        self.attempt = 0
        self.total_wait_time = 0.0
        self.success = False
        self.last_error: str | None = None

    async def execute(
        self,
        coro_func: Callable[..., Coroutine[Any, Any, T]],
        *args: Any,
        **kwargs: Any,
    ) -> T:
        """Execute function with retry tracking.

        Args:
            coro_func: Function to execute
            *args: Positional arguments
            **kwargs: Keyword arguments

        Returns:
            Result of the function
        """
        self.attempt = 0
        self.total_wait_time = 0.0
        last_exception: Exception | None = None

        while self.attempt <= self.max_retries:
            try:
                result = await coro_func(*args, **kwargs)
                self.success = True
                self.last_error = None
                return result
            except self.retryable_exceptions as e:
                last_exception = e
                self.last_error = str(e)
                self.attempt += 1

                if self.attempt > self.max_retries:
                    self.success = False
                    logger.warning(
                        "Operation failed after retries",
                        operation=self.operation_name,
                        attempts=self.attempt,
                        total_wait=f"{self.total_wait_time:.2f}s",
                        error=str(e),
                    )
                    raise

                wait_time = min(
                    self.max_wait,
                    self.min_wait * (DEFAULT_EXPONENTIAL_BASE ** (self.attempt - 1)),
                )
                self.total_wait_time += wait_time

                logger.debug(
                    "Retrying operation",
                    operation=self.operation_name,
                    attempt=self.attempt,
                    wait=f"{wait_time:.2f}s",
                )

                await asyncio.sleep(wait_time)

        if last_exception:
            raise last_exception
        raise RuntimeError("Unexpected retry state")

    def get_stats(self) -> dict[str, Any]:
        """Get retry statistics.

        Returns:
            Dict with retry stats
        """
        return {
            "operation": self.operation_name,
            "attempts": self.attempt,
            "max_retries": self.max_retries,
            "total_wait_time": self.total_wait_time,
            "success": self.success,
            "last_error": self.last_error,
        }


# Pre-configured retry decorators for common scenarios
api_retry = with_retry(max_retries=3, min_wait=1, max_wait=30)
db_retry = with_retry(max_retries=5, min_wait=0.5, max_wait=10)
network_retry = with_retry(max_retries=3, min_wait=2, max_wait=60)
