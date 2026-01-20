"""Tests for retry utilities."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.utils.retry import (
    with_retry,
    with_retry_sync,
    retry_async,
    RetryContext,
    RETRYABLE_EXCEPTIONS,
    DEFAULT_MAX_RETRIES,
)


class TestWithRetry:
    """Tests for with_retry decorator."""

    @pytest.mark.asyncio
    async def test_success_no_retry(self):
        """Test successful call doesn't retry."""
        call_count = 0

        @with_retry(max_retries=3)
        async def successful_func():
            nonlocal call_count
            call_count += 1
            return "success"

        result = await successful_func()

        assert result == "success"
        assert call_count == 1

    @pytest.mark.asyncio
    async def test_retry_on_failure(self):
        """Test retries on retryable exception."""
        call_count = 0

        @with_retry(max_retries=3, min_wait=0.01, max_wait=0.1)
        async def failing_then_success():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ConnectionError("Connection failed")
            return "success"

        result = await failing_then_success()

        assert result == "success"
        assert call_count == 3

    @pytest.mark.asyncio
    async def test_exhausts_retries(self):
        """Test raises after exhausting retries."""
        call_count = 0

        @with_retry(max_retries=2, min_wait=0.01, max_wait=0.1)
        async def always_fails():
            nonlocal call_count
            call_count += 1
            raise ConnectionError("Always fails")

        with pytest.raises(ConnectionError):
            await always_fails()

        assert call_count == 3  # Initial + 2 retries

    @pytest.mark.asyncio
    async def test_no_retry_on_non_retryable(self):
        """Test doesn't retry on non-retryable exception."""
        call_count = 0

        @with_retry(max_retries=3, min_wait=0.01)
        async def raises_value_error():
            nonlocal call_count
            call_count += 1
            raise ValueError("Not retryable")

        with pytest.raises(ValueError):
            await raises_value_error()

        assert call_count == 1


class TestRetryAsync:
    """Tests for retry_async function."""

    @pytest.mark.asyncio
    async def test_success_no_retry(self):
        """Test successful call doesn't retry."""
        async def success():
            return "result"

        result = await retry_async(success)
        assert result == "result"

    @pytest.mark.asyncio
    async def test_retry_on_failure(self):
        """Test retries on failure."""
        call_count = 0

        async def fail_twice():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise TimeoutError("Timeout")
            return "success"

        result = await retry_async(
            fail_twice,
            max_retries=3,
            min_wait=0.01,
            max_wait=0.1,
        )

        assert result == "success"
        assert call_count == 3

    @pytest.mark.asyncio
    async def test_callback_on_retry(self):
        """Test callback is called on each retry."""
        retries = []

        def on_retry(attempt, exc):
            retries.append((attempt, str(exc)))

        async def fail_twice():
            if len(retries) < 2:
                raise ConnectionError("Failed")
            return "success"

        await retry_async(
            fail_twice,
            max_retries=3,
            min_wait=0.01,
            on_retry=on_retry,
        )

        assert len(retries) == 2

    @pytest.mark.asyncio
    async def test_with_args(self):
        """Test passing args to function."""
        async def add(a, b):
            return a + b

        result = await retry_async(add, 1, 2)
        assert result == 3

    @pytest.mark.asyncio
    async def test_with_kwargs(self):
        """Test passing kwargs to function."""
        async def greet(name, greeting="Hello"):
            return f"{greeting}, {name}"

        result = await retry_async(greet, "World", greeting="Hi")
        assert result == "Hi, World"


class TestRetryContext:
    """Tests for RetryContext class."""

    @pytest.mark.asyncio
    async def test_successful_execution(self):
        """Test successful execution tracking."""
        ctx = RetryContext("test_op", max_retries=3)

        async def success():
            return "result"

        result = await ctx.execute(success)

        assert result == "result"
        assert ctx.success is True
        assert ctx.attempt == 0
        assert ctx.last_error is None

    @pytest.mark.asyncio
    async def test_retry_tracking(self):
        """Test retry attempts are tracked."""
        ctx = RetryContext(
            "test_op",
            max_retries=3,
            min_wait=0.01,
            max_wait=0.1,
        )
        call_count = 0

        async def fail_twice():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ConnectionError("Failed")
            return "success"

        result = await ctx.execute(fail_twice)

        assert result == "success"
        # After 2 failures, attempt is incremented to 2
        # The 3rd call succeeds before incrementing again
        assert ctx.attempt == 2
        assert ctx.success is True
        assert ctx.total_wait_time > 0

    @pytest.mark.asyncio
    async def test_failure_tracking(self):
        """Test failure is tracked properly."""
        ctx = RetryContext(
            "test_op",
            max_retries=2,
            min_wait=0.01,
            max_wait=0.1,
        )

        async def always_fails():
            raise TimeoutError("Always times out")

        with pytest.raises(TimeoutError):
            await ctx.execute(always_fails)

        assert ctx.success is False
        assert ctx.attempt == 3
        assert ctx.last_error == "Always times out"

    def test_get_stats(self):
        """Test getting statistics."""
        ctx = RetryContext("test_op", max_retries=3)
        ctx.attempt = 2
        ctx.total_wait_time = 1.5
        ctx.success = True

        stats = ctx.get_stats()

        assert stats["operation"] == "test_op"
        assert stats["attempts"] == 2
        assert stats["max_retries"] == 3
        assert stats["total_wait_time"] == 1.5
        assert stats["success"] is True


class TestRetryableExceptions:
    """Tests for retryable exception types."""

    def test_connection_error_is_retryable(self):
        """Test ConnectionError is retryable."""
        assert ConnectionError in RETRYABLE_EXCEPTIONS

    def test_timeout_error_is_retryable(self):
        """Test TimeoutError is retryable."""
        assert TimeoutError in RETRYABLE_EXCEPTIONS

    def test_os_error_is_retryable(self):
        """Test OSError is retryable."""
        assert OSError in RETRYABLE_EXCEPTIONS


class TestDefaultValues:
    """Tests for default configuration values."""

    def test_default_max_retries(self):
        """Test default max retries is 3."""
        assert DEFAULT_MAX_RETRIES == 3
