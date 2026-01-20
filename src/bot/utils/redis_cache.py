"""Redis caching for deduplication and state persistence."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import redis.asyncio as redis
import structlog

if TYPE_CHECKING:
    from bot.config import Settings

logger = structlog.get_logger()

# Redis key prefixes for state persistence
POSITIONS_PREFIX = "bot:positions:"
STATS_KEY = "bot:stats"
TRADES_KEY = "bot:trades:history"
STRATEGY_PREFIX = "bot:strategy:"


class RedisCache:
    """Async Redis cache for news deduplication and state persistence."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: redis.Redis | None = None

    async def connect(self) -> None:
        """Connect to Redis."""
        self._client = redis.from_url(self.settings.redis_url)
        await self._client.ping()
        logger.info("Redis connected", url=self.settings.redis_url)

    async def disconnect(self) -> None:
        """Close Redis connection."""
        if self._client:
            await self._client.aclose()
            self._client = None
        logger.info("Redis disconnected")

    async def is_seen(self, key: str) -> bool:
        """Check if a key has been seen before.

        Args:
            key: The key to check (e.g., news article ID).

        Returns:
            True if the key exists in cache.
        """
        if not self._client:
            raise RuntimeError("Redis not connected")
        return await self._client.exists(key) > 0

    async def mark_seen(self, key: str, ttl_seconds: int = 86400) -> None:
        """Mark a key as seen with optional TTL.

        Args:
            key: The key to mark.
            ttl_seconds: Time-to-live in seconds (default 24 hours).
        """
        if not self._client:
            raise RuntimeError("Redis not connected")
        await self._client.set(key, "1", ex=ttl_seconds)

    async def get_state(self, key: str) -> str | None:
        """Get a state value."""
        if not self._client:
            raise RuntimeError("Redis not connected")
        value = await self._client.get(key)
        return value.decode() if value else None

    async def set_state(self, key: str, value: str, ttl_seconds: int | None = None) -> None:
        """Set a state value."""
        if not self._client:
            raise RuntimeError("Redis not connected")
        await self._client.set(key, value, ex=ttl_seconds)

    # ==================== Position Persistence ====================

    async def save_position(self, market_id: str, position_data: dict[str, Any]) -> None:
        """Save a position to Redis.

        Args:
            market_id: Market identifier
            position_data: Position data as dict (must be JSON serializable)
        """
        if not self._client:
            return
        try:
            key = f"{POSITIONS_PREFIX}{market_id}"
            # Add timestamp
            position_data["saved_at"] = datetime.now(timezone.utc).isoformat()
            await self._client.set(key, json.dumps(position_data), ex=604800)  # 7 days TTL
            logger.debug("Position saved", market_id=market_id)
        except Exception as e:
            logger.warning("Failed to save position", error=str(e))

    async def load_position(self, market_id: str) -> dict[str, Any] | None:
        """Load a position from Redis.

        Args:
            market_id: Market identifier

        Returns:
            Position data dict or None if not found
        """
        if not self._client:
            return None
        try:
            key = f"{POSITIONS_PREFIX}{market_id}"
            data = await self._client.get(key)
            if data:
                return json.loads(data.decode())
        except Exception as e:
            logger.warning("Failed to load position", error=str(e))
        return None

    async def load_all_positions(self) -> dict[str, dict[str, Any]]:
        """Load all saved positions from Redis.

        Returns:
            Dict of market_id -> position data
        """
        if not self._client:
            return {}
        try:
            positions = {}
            pattern = f"{POSITIONS_PREFIX}*"
            async for key in self._client.scan_iter(pattern):
                data = await self._client.get(key)
                if data:
                    market_id = key.decode().replace(POSITIONS_PREFIX, "")
                    positions[market_id] = json.loads(data.decode())
            if positions:
                logger.info("Loaded positions from Redis", count=len(positions))
            return positions
        except Exception as e:
            logger.warning("Failed to load positions", error=str(e))
            return {}

    async def delete_position(self, market_id: str) -> None:
        """Delete a position from Redis (when closed)."""
        if not self._client:
            return
        try:
            key = f"{POSITIONS_PREFIX}{market_id}"
            await self._client.delete(key)
            logger.debug("Position deleted", market_id=market_id)
        except Exception as e:
            logger.warning("Failed to delete position", error=str(e))

    # ==================== Stats Persistence ====================

    async def save_stats(self, stats: dict[str, Any]) -> None:
        """Save bot statistics to Redis.

        Args:
            stats: Stats dict with realized_pnl, total_trades, peak_balance, etc.
        """
        if not self._client:
            return
        try:
            stats["saved_at"] = datetime.now(timezone.utc).isoformat()
            await self._client.set(STATS_KEY, json.dumps(stats))
            logger.debug("Stats saved to Redis")
        except Exception as e:
            logger.warning("Failed to save stats", error=str(e))

    async def load_stats(self) -> dict[str, Any] | None:
        """Load bot statistics from Redis.

        Returns:
            Stats dict or None if not found
        """
        if not self._client:
            return None
        try:
            data = await self._client.get(STATS_KEY)
            if data:
                stats = json.loads(data.decode())
                logger.info("Loaded stats from Redis", realized_pnl=stats.get("realized_pnl", 0))
                return stats
        except Exception as e:
            logger.warning("Failed to load stats", error=str(e))
        return None

    # ==================== Trade History Persistence ====================

    async def save_trade(self, trade_data: dict[str, Any]) -> None:
        """Append a trade to the history list.

        Args:
            trade_data: Trade data as dict
        """
        if not self._client:
            return
        try:
            trade_data["saved_at"] = datetime.now(timezone.utc).isoformat()
            await self._client.lpush(TRADES_KEY, json.dumps(trade_data))
            # Keep only last 1000 trades
            await self._client.ltrim(TRADES_KEY, 0, 999)
            logger.debug("Trade saved to history")
        except Exception as e:
            logger.warning("Failed to save trade", error=str(e))

    async def load_trades(self, limit: int = 100) -> list[dict[str, Any]]:
        """Load recent trade history from Redis.

        Args:
            limit: Maximum number of trades to load

        Returns:
            List of trade dicts (newest first)
        """
        if not self._client:
            return []
        try:
            data = await self._client.lrange(TRADES_KEY, 0, limit - 1)
            trades = [json.loads(t.decode()) for t in data]
            if trades:
                logger.info("Loaded trade history", count=len(trades))
            return trades
        except Exception as e:
            logger.warning("Failed to load trades", error=str(e))
            return []

    # ==================== Strategy Performance Persistence ====================

    async def save_strategy_stats(self, strategy_name: str, stats: dict[str, Any]) -> None:
        """Save strategy-specific stats.

        Args:
            strategy_name: Name of the strategy
            stats: Stats dict (wins, losses, pnl, win_rate, etc.)
        """
        if not self._client:
            return
        try:
            key = f"{STRATEGY_PREFIX}{strategy_name}:stats"
            stats["saved_at"] = datetime.now(timezone.utc).isoformat()
            await self._client.set(key, json.dumps(stats))
        except Exception as e:
            logger.warning("Failed to save strategy stats", error=str(e))

    async def load_strategy_stats(self, strategy_name: str) -> dict[str, Any] | None:
        """Load strategy-specific stats.

        Args:
            strategy_name: Name of the strategy

        Returns:
            Stats dict or None
        """
        if not self._client:
            return None
        try:
            key = f"{STRATEGY_PREFIX}{strategy_name}:stats"
            data = await self._client.get(key)
            if data:
                return json.loads(data.decode())
        except Exception as e:
            logger.warning("Failed to load strategy stats", error=str(e))
        return None

    async def load_all_strategy_stats(self) -> dict[str, dict[str, Any]]:
        """Load all strategy stats.

        Returns:
            Dict of strategy_name -> stats
        """
        if not self._client:
            return {}
        try:
            stats = {}
            pattern = f"{STRATEGY_PREFIX}*:stats"
            async for key in self._client.scan_iter(pattern):
                data = await self._client.get(key)
                if data:
                    # Extract strategy name from key
                    key_str = key.decode()
                    name = key_str.replace(STRATEGY_PREFIX, "").replace(":stats", "")
                    stats[name] = json.loads(data.decode())
            return stats
        except Exception as e:
            logger.warning("Failed to load strategy stats", error=str(e))
            return {}
