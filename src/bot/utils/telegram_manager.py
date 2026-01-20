"""Enhanced Telegram bot management system for complete bot control.

Features:
- Start/stop/pause bot and individual strategies
- Real-time status and statistics
- API health monitoring
- Trade notifications and alerts
- Configuration management
- P&L tracking
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any

import aiohttp
import structlog

if TYPE_CHECKING:
    from bot.config import Settings
    from bot.strategies.manager import StrategyManager

logger = structlog.get_logger()


class BotState(str, Enum):
    """Current state of the trading bot."""

    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPING = "stopping"
    ERROR = "error"


@dataclass
class APIStats:
    """Track API usage statistics."""

    name: str
    requests: int = 0
    errors: int = 0
    rate_limits: int = 0
    last_error: str = ""
    last_used: datetime | None = None
    avg_latency_ms: float = 0.0
    is_healthy: bool = True

    def record_call(self, success: bool, latency_ms: float = 0) -> None:
        """Record an API call."""
        self.requests += 1
        self.last_used = datetime.now(timezone.utc)
        if not success:
            self.errors += 1
        # Rolling average latency
        if self.avg_latency_ms == 0:
            self.avg_latency_ms = latency_ms
        else:
            self.avg_latency_ms = (self.avg_latency_ms * 0.9) + (latency_ms * 0.1)
        # Update health based on error rate
        if self.requests >= 10:
            error_rate = self.errors / self.requests
            self.is_healthy = error_rate < 0.1  # Healthy if <10% errors


@dataclass
class ActionStats:
    """Track bot actions and statistics."""

    trades: int = 0
    trades_success: int = 0
    trades_failed: int = 0
    arbitrage_scans: int = 0
    arbitrage_opportunities: int = 0
    news_checked: int = 0
    markets_matched: int = 0
    ai_analyses: int = 0
    strategies_active: int = 0
    last_trade_time: datetime | None = None
    last_scan_time: datetime | None = None


@dataclass
class BotInfo:
    """Complete bot status and statistics."""

    state: BotState = BotState.STOPPED
    mode: str = "SIMULATION"
    strategy: str = "ALL STRATEGIES"
    uptime_seconds: float = 0.0
    start_time: datetime | None = None

    # Statistics
    actions: ActionStats = field(default_factory=ActionStats)

    # API usage tracking
    apis: dict[str, APIStats] = field(default_factory=dict)

    # Portfolio
    bankroll: float = 1000.0
    exposure_pct: float = 0.0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    open_positions: int = 0
    daily_pnl: float = 0.0

    # Error tracking (rolling window)
    last_error: str = ""
    error_count: int = 0  # Count of errors in rolling window
    critical_errors: list[str] = field(default_factory=list)
    error_timestamps: list[datetime] = field(default_factory=list)  # For rolling window
    total_errors_all_time: int = 0  # Cumulative count for debugging

    # Standby status (API rate limiting)
    standby_apis: dict[str, int] = field(default_factory=dict)  # api_name -> remaining_seconds

    def get_uptime_str(self) -> str:
        """Get formatted uptime string."""
        if not self.start_time:
            return "Not started"

        seconds = int((datetime.now(timezone.utc) - self.start_time).total_seconds())
        hours, remainder = divmod(seconds, 3600)
        minutes, secs = divmod(remainder, 60)

        if hours > 24:
            days = hours // 24
            return f"{days}d {hours % 24}h {minutes}m"
        elif hours > 0:
            return f"{hours}h {minutes}m"
        else:
            return f"{minutes}m {secs}s"


class TelegramBotManager:
    """Comprehensive Telegram bot manager for complete trading bot control."""

    def __init__(self, bot_token: str, chat_id: str) -> None:
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.api_url = f"https://api.telegram.org/bot{bot_token}"
        self._session: aiohttp.ClientSession | None = None

        # Bot control
        self._bot_instance: Any = None
        self._strategy_manager: StrategyManager | None = None
        self._info = BotInfo()
        self._stop_event = asyncio.Event()
        self._allowed_chat_ids: set[str] = {chat_id}

        # Track user state for multi-step operations
        self._user_states: dict[str, dict] = {}

        # API stats
        self._api_stats: dict[str, APIStats] = {}

        # Trade history
        self._recent_trades: list[dict] = []

        # Initialize default API trackers
        self._init_api_trackers()

    def _init_api_trackers(self) -> None:
        """Initialize API usage trackers."""
        apis = ["NewsAPI", "DeepSeek", "Polymarket", "Gamma", "Redis", "CLOB"]
        for api in apis:
            self._api_stats[api] = APIStats(name=api)

    def set_bot_instance(self, bot: Any) -> None:
        """Set the trading bot instance for control."""
        self._bot_instance = bot

    def set_strategy_manager(self, manager: StrategyManager) -> None:
        """Set the strategy manager for strategy control."""
        self._strategy_manager = manager

    def update_bot_state(self, state: BotState, mode: str = "SIMULATION") -> None:
        """Update bot state."""
        self._info.state = state
        self._info.mode = mode

        if state == BotState.RUNNING and not self._info.start_time:
            self._info.start_time = datetime.now(timezone.utc)
        elif state == BotState.STOPPED:
            self._info.start_time = None

    def update_strategy(self, strategy: str) -> None:
        """Update active strategy."""
        self._info.strategy = strategy

    def track_api_call(
        self, api_name: str, success: bool = True, latency_ms: float = 0
    ) -> None:
        """Track API call and record statistics."""
        if api_name not in self._api_stats:
            self._api_stats[api_name] = APIStats(name=api_name)

        self._api_stats[api_name].record_call(success, latency_ms)

    def track_rate_limit(self, api_name: str) -> None:
        """Track API rate limit hits."""
        if api_name not in self._api_stats:
            self._api_stats[api_name] = APIStats(name=api_name)

        stats = self._api_stats[api_name]
        stats.rate_limits += 1
        stats.last_error = f"Rate limited at {datetime.now(timezone.utc).isoformat()}"
        stats.is_healthy = False

    def track_action(self, action: str, details: dict | None = None) -> None:
        """Track bot actions."""
        actions = self._info.actions

        if action == "trade":
            actions.trades += 1
            if details:
                if details.get("success"):
                    actions.trades_success += 1
                    actions.last_trade_time = datetime.now(timezone.utc)
                    # Add to recent trades
                    self._recent_trades.append(
                        {
                            "time": datetime.now(timezone.utc).isoformat(),
                            "market": details.get("market", "")[:40],
                            "outcome": details.get("outcome", ""),
                            "size": details.get("size", 0),
                            "profit": details.get("profit", 0),
                        }
                    )
                    # Keep only last 20 trades
                    self._recent_trades = self._recent_trades[-20:]
                else:
                    actions.trades_failed += 1
        elif action == "arbitrage_scan":
            actions.arbitrage_scans += 1
            actions.last_scan_time = datetime.now(timezone.utc)
            if details and details.get("opportunities"):
                actions.arbitrage_opportunities += details["opportunities"]
        elif action == "news_checked":
            actions.news_checked += 1
        elif action == "markets_matched":
            actions.markets_matched += 1
        elif action == "ai_analysis":
            actions.ai_analyses += 1

    def update_portfolio_stats(
        self,
        exposure_pct: float = 0.0,
        realized_pnl: float = 0.0,
        unrealized_pnl: float = 0.0,
        open_positions: int = 0,
        daily_pnl: float = 0.0,
        bankroll: float = 0.0,
    ) -> None:
        """Update portfolio statistics."""
        self._info.exposure_pct = exposure_pct
        self._info.realized_pnl = realized_pnl
        self._info.unrealized_pnl = unrealized_pnl
        self._info.open_positions = open_positions
        self._info.daily_pnl = daily_pnl
        if bankroll > 0:
            self._info.bankroll = bankroll

    def record_error(self, error: str, critical: bool = False) -> None:
        """Record an error with rolling window tracking.

        Uses a 30-minute rolling window to keep error count meaningful.
        Auto-cleans old errors on each call.
        """
        now = datetime.now(timezone.utc)

        # Clean up old errors (older than 30 minutes)
        self._cleanup_old_errors(now)

        # Record the new error
        self._info.last_error = error
        self._info.error_timestamps.append(now)
        self._info.total_errors_all_time += 1

        # Update rolling window count
        self._info.error_count = len(self._info.error_timestamps)

        if critical:
            self._info.critical_errors.append(
                f"{now.isoformat()}: {error}"
            )
            # Keep only last 10 critical errors
            self._info.critical_errors = self._info.critical_errors[-10:]

    def _cleanup_old_errors(self, now: datetime | None = None) -> None:
        """Remove errors older than 30 minutes from rolling window.

        Args:
            now: Current time (for testing), defaults to UTC now
        """
        if now is None:
            now = datetime.now(timezone.utc)

        from datetime import timedelta
        cutoff = now - timedelta(minutes=30)

        # Filter to keep only recent errors
        self._info.error_timestamps = [
            ts for ts in self._info.error_timestamps
            if ts > cutoff
        ]

        # Update count
        self._info.error_count = len(self._info.error_timestamps)

    def reset_error_count(self) -> None:
        """Manually reset error tracking (for /reset command)."""
        self._info.error_count = 0
        self._info.error_timestamps = []
        self._info.last_error = ""
        # Don't reset total_errors_all_time - keep for debugging

    def update_standby_status(self, api_name: str, remaining_seconds: int) -> None:
        """Update standby status for an API.

        Args:
            api_name: Name of the API (e.g., 'newsapi')
            remaining_seconds: Seconds remaining in standby (0 = no longer in standby)
        """
        if remaining_seconds > 0:
            self._info.standby_apis[api_name] = remaining_seconds
        elif api_name in self._info.standby_apis:
            del self._info.standby_apis[api_name]

    async def connect(self) -> None:
        """Initialize HTTP session with platform-appropriate timeout."""
        import sys

        if not self._session:
            # Use longer timeout on Windows (network issues more common)
            timeout = 30 if sys.platform == "win32" else 10
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=timeout)
            )
            self._default_timeout = timeout

        # Verify bot token with retry
        max_retries = 3
        last_error = None

        for attempt in range(max_retries):
            try:
                result = await self._api_call("getMe")
                bot_info = result.get("result", {})
                logger.info(
                    "Telegram bot manager connected",
                    bot_username=bot_info.get("username"),
                    bot_id=bot_info.get("id"),
                    platform=sys.platform,
                )
                return
            except Exception as e:
                last_error = e
                if attempt < max_retries - 1:
                    wait_time = 2 ** attempt  # Exponential backoff: 1s, 2s, 4s
                    logger.warning(
                        f"Telegram connection attempt {attempt + 1} failed, retrying in {wait_time}s",
                        error=str(e),
                    )
                    await asyncio.sleep(wait_time)

        logger.error("Failed to verify telegram bot token after retries", error=str(last_error))
        raise last_error if last_error else Exception("Unknown connection error")

    async def stop(self) -> None:
        """Stop the telegram manager."""
        logger.info("Stopping Telegram manager...")
        self._stop_event.set()

    async def disconnect(self) -> None:
        """Close connections."""
        if self._session:
            await self._session.close()
            self._session = None
        logger.info("Telegram bot manager disconnected")

    async def start_polling(self) -> None:
        """Start polling for Telegram updates."""
        logger.info("Starting Telegram bot polling")

        # Send startup message
        await self.send_startup_message()

        # Start polling loop
        offset = 0
        while not self._stop_event.is_set():
            try:
                updates = await self._get_updates(offset=offset)

                if updates:
                    for update in updates:
                        await self._process_update(update)
                        update_id = update.get("update_id", 0)
                        offset = update_id + 1

                await asyncio.sleep(1.0)

            except asyncio.CancelledError:
                logger.info("Telegram polling cancelled")
                break
            except Exception as e:
                logger.warning("Error in Telegram polling", error=str(e))
                await asyncio.sleep(5.0)

    async def _get_updates(self, offset: int = 0, timeout: int | None = None) -> list:
        """Get updates from Telegram with platform-aware timeout."""
        import sys

        if not self._session:
            await self.connect()

        # Use longer timeout on Windows
        if timeout is None:
            timeout = getattr(self, "_default_timeout", 10)
            if sys.platform == "win32":
                timeout = max(timeout, 20)  # At least 20s on Windows

        url = f"{self.api_url}/getUpdates"
        params = {
            "timeout": timeout,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset > 0:
            params["offset"] = offset

        try:
            async with self._session.get(
                url, params=params, timeout=aiohttp.ClientTimeout(total=timeout + 10)
            ) as resp:
                if resp.status != 200:
                    return []
                result = await resp.json()
                if not result.get("ok"):
                    return []
                return result.get("result", [])
        except asyncio.TimeoutError:
            return []
        except aiohttp.ClientError as e:
            # Handle common connection errors gracefully
            if "ConnectionResetError" in str(type(e).__name__) or "ConnectionReset" in str(e):
                logger.debug("Connection reset during Telegram poll, will retry")
            else:
                logger.warning("Telegram polling client error", error=str(e))
            return []
        except Exception as e:
            logger.warning("Failed to get Telegram updates", error=str(e))
            return []

    async def _process_update(self, update: dict) -> None:
        """Process a Telegram update."""
        chat_id = self._extract_chat_id(update)
        if chat_id and str(chat_id) not in self._allowed_chat_ids:
            logger.debug("Ignoring message from unauthorized chat", chat_id=chat_id)
            return

        if "callback_query" in update:
            await self._handle_callback_query(update["callback_query"])
            return

        if "message" in update:
            message = update["message"]
            text = message.get("text", "")
            if text.startswith("/"):
                await self._handle_command(text, message)

    def _extract_chat_id(self, update: dict) -> int | None:
        """Extract chat ID from update."""
        if "callback_query" in update:
            return update["callback_query"].get("message", {}).get("chat", {}).get("id")
        elif "message" in update:
            return update["message"].get("chat", {}).get("id")
        return None

    async def _handle_command(self, command: str, message: dict) -> None:
        """Handle bot commands."""
        logger.info("Received command", command=command)
        cmd = command.lower().strip().split()[0]
        args = command.split()[1:] if len(command.split()) > 1 else []

        commands = {
            "/start": self.send_startup_message,
            "/menu": self.send_main_menu,
            "/status": self.send_status,
            "/stats": self.send_detailed_stats,
            "/apis": self.send_api_stats,
            "/trades": self.send_trade_history,
            "/strategies": self.send_strategy_menu,
            "/pnl": self.send_pnl_report,
            "/stop": self.stop_bot,
            "/pause": self.pause_bot,
            "/resume": self.resume_bot,
            "/help": self.send_help,
            "/config": self.send_config,
            "/health": self.send_health_check,
            "/errors": self.send_error_log,
            "/reset": self.reset_stats,
            "/quick": self.send_quick_status,
            "/risk": self.send_risk_status,
            "/audit": self.send_audit_events,
            "/resilience": self.send_resilience_status,
        }

        handler = commands.get(cmd)
        if handler:
            if args:
                await handler(args)
            else:
                await handler()
        else:
            await self.send_message("❓ Unknown command. Try /help")

    async def _handle_callback_query(self, callback_query: dict) -> None:
        """Handle callback queries from inline buttons."""
        query_id = callback_query.get("id")
        data = callback_query.get("data", "")

        await self._answer_callback_query(query_id)
        await self.handle_callback(data)

    async def _answer_callback_query(
        self, query_id: str | None, text: str | None = None
    ) -> None:
        """Answer a callback query."""
        if not self._session or not query_id:
            return

        try:
            url = f"{self.api_url}/answerCallbackQuery"
            data: dict[str, Any] = {"callback_query_id": str(query_id)}
            if text:
                data["text"] = text
                data["show_alert"] = True
            async with self._session.post(url, json=data):
                pass
        except Exception:
            pass

    async def _api_call(self, method: str, data: dict | None = None) -> dict:
        """Make API call to Telegram."""
        if not self._session:
            await self.connect()

        url = f"{self.api_url}/{method}"
        async with self._session.post(url, json=data) as resp:
            if resp.status != 200:
                raise Exception(f"Telegram API error: {resp.status}")
            result = await resp.json()
            if not result.get("ok"):
                raise Exception(f"Telegram API error: {result.get('description')}")
            return result

    async def send_message(
        self, text: str, parse_mode: str = "HTML", reply_markup: dict | None = None
    ) -> bool:
        """Send message to configured chat."""
        try:
            data = {"chat_id": self.chat_id, "text": text, "parse_mode": parse_mode}
            if reply_markup:
                data["reply_markup"] = reply_markup
            await self._api_call("sendMessage", data)
            return True
        except Exception as e:
            logger.warning("Failed to send telegram message", error=str(e))
            return False

    async def send_main_menu(self, args: list | None = None) -> None:
        """Send main control menu."""
        state_emoji = {
            BotState.RUNNING: "🟢",
            BotState.PAUSED: "🟡",
            BotState.STOPPED: "🔴",
            BotState.STOPPING: "🟠",
            BotState.STARTING: "🔵",
            BotState.ERROR: "🔥",
        }.get(self._info.state, "⚪")

        # Mode emoji - important distinction
        mode_emoji = "🎮" if self._info.mode == "SIMULATION" else "💰"
        mode_text = "SIMULATION (No Real $)" if self._info.mode == "SIMULATION" else "LIVE TRADING"

        pnl_emoji = "📈" if self._info.realized_pnl >= 0 else "📉"

        # Build standby status line if any APIs are in standby
        standby_line = ""
        if self._info.standby_apis:
            standby_parts = []
            for api, seconds in self._info.standby_apis.items():
                minutes = seconds // 60
                standby_parts.append(f"{api.upper()}: {minutes}m")
            standby_line = f"\n⏸️ <b>Standby:</b> {', '.join(standby_parts)}"

        message = f"""
🤖 <b>Polymarket Trading Bot</b>

{state_emoji} <b>Status:</b> {self._info.state.value.upper()}
{mode_emoji} <b>Mode:</b> {mode_text}
⏱️ <b>Uptime:</b> {self._info.get_uptime_str()}{standby_line}

{pnl_emoji} <b>P&L:</b> ${self._info.realized_pnl:+.2f}
📊 <b>Today:</b> ${self._info.daily_pnl:+.2f}
💼 <b>Exposure:</b> {self._info.exposure_pct:.1%}
📋 <b>Positions:</b> {self._info.open_positions}
"""

        # Build control buttons based on current state
        control_buttons = []
        if self._info.state == BotState.STOPPED:
            control_buttons = [
                {"text": "▶️ START", "callback_data": "start"},
                {"text": "🔄 Refresh", "callback_data": "refresh"},
            ]
        elif self._info.state == BotState.RUNNING:
            control_buttons = [
                {"text": "⏸️ PAUSE", "callback_data": "pause"},
                {"text": "⏹️ STOP", "callback_data": "stop"},
                {"text": "🔄", "callback_data": "refresh"},
            ]
        elif self._info.state == BotState.PAUSED:
            control_buttons = [
                {"text": "▶️ RESUME", "callback_data": "start"},
                {"text": "⏹️ STOP", "callback_data": "stop"},
                {"text": "🔄", "callback_data": "refresh"},
            ]
        else:
            control_buttons = [{"text": "🔄 Refresh", "callback_data": "refresh"}]

        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "📊 Status", "callback_data": "status"},
                    {"text": "📈 P&L", "callback_data": "pnl"},
                    {"text": "📋 Trades", "callback_data": "trades"},
                ],
                [
                    {"text": "🎯 Strategies", "callback_data": "strategies"},
                    {"text": "🔌 APIs", "callback_data": "apis"},
                    {"text": "💊 Health", "callback_data": "health"},
                ],
                control_buttons,
            ]
        }

        await self.send_message(message.strip(), reply_markup=keyboard)

    async def send_status(self, args: list | None = None) -> None:
        """Send comprehensive status message."""
        actions = self._info.actions
        uptime = self._info.get_uptime_str()

        state_emoji = {
            BotState.RUNNING: "🟢",
            BotState.PAUSED: "🟡",
            BotState.STOPPED: "🔴",
            BotState.ERROR: "🔥",
        }.get(self._info.state, "⚪")

        pnl_emoji = "📈" if self._info.realized_pnl >= 0 else "📉"

        # Calculate win rate
        total_trades = actions.trades_success + actions.trades_failed
        win_rate = actions.trades_success / total_trades if total_trades > 0 else 0

        message = f"""
🤖 <b>Bot Status</b>

{state_emoji} <b>State:</b> {self._info.state.value.upper()}
🎮 <b>Mode:</b> {self._info.mode}
⚡ <b>Strategy:</b> {self._info.strategy}
⏱️ <b>Uptime:</b> {uptime}

💼 <b>Portfolio:</b>
{pnl_emoji} P&L: ${self._info.realized_pnl:+.2f}
📊 Today: ${self._info.daily_pnl:+.2f}
💰 Bankroll: ${self._info.bankroll:.2f}
📈 Exposure: {self._info.exposure_pct:.1%}
📋 Positions: {self._info.open_positions}

🎯 <b>Activity:</b>
• Trades: {actions.trades} (✓{actions.trades_success} ✗{actions.trades_failed})
• Win Rate: {win_rate:.1%}
• Arb Scans: {actions.arbitrage_scans}
• Arb Opps: {actions.arbitrage_opportunities}
• News: {actions.news_checked}
• AI Analyses: {actions.ai_analyses}

⚠️ <b>Errors:</b> {self._info.error_count}
"""
        if self._info.last_error:
            message += f"\n<i>Last: {self._info.last_error[:50]}...</i>"

        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "📊 Details", "callback_data": "stats"},
                    {"text": "🔄 Refresh", "callback_data": "status"},
                ],
                [{"text": "◀️ Menu", "callback_data": "menu"}],
            ]
        }

        await self.send_message(message.strip(), reply_markup=keyboard)

    async def send_detailed_stats(self, args: list | None = None) -> None:
        """Send detailed statistics."""
        if self._strategy_manager:
            stats = self._strategy_manager.get_stats()
            strategy_stats = self._strategy_manager.get_all_strategy_stats()

            message = f"""
📊 <b>Detailed Statistics</b>

<b>Overall:</b>
• Total Trades: {stats.total_trades}
• Total P&L: ${stats.total_pnl:.2f}
• Exposure: ${stats.total_exposure:.2f}
• Best: {stats.best_strategy}
• Worst: {stats.worst_strategy}

<b>By Strategy:</b>
"""
            for name, s in strategy_stats.items():
                emoji = "🟢" if s.state.value == "running" else "🔴"
                message += f"\n{emoji} <b>{name}:</b>\n"
                message += f"   P&L: ${s.realized_pnl:.2f} | WR: {s.win_rate:.0%}\n"
                message += f"   Trades: {s.trades_total} | Exposure: ${s.exposure_usd:.2f}\n"
        else:
            message = "📊 <b>Statistics</b>\n\nNo strategy manager available."

        keyboard = {
            "inline_keyboard": [
                [{"text": "◀️ Back", "callback_data": "menu"}],
            ]
        }

        await self.send_message(message.strip(), reply_markup=keyboard)

    async def send_api_stats(self, args: list | None = None) -> None:
        """Send API usage statistics."""
        lines = ["🔌 <b>API Health & Usage</b>\n"]

        for api_name, stats in self._api_stats.items():
            if stats.requests > 0:
                health = "🟢" if stats.is_healthy else "🔴"
                error_rate = stats.errors / stats.requests * 100

                lines.append(f"\n{health} <b>{api_name}:</b>")
                lines.append(f"   Requests: {stats.requests}")
                lines.append(f"   Errors: {stats.errors} ({error_rate:.1f}%)")
                lines.append(f"   Rate Limits: {stats.rate_limits}")
                lines.append(f"   Avg Latency: {stats.avg_latency_ms:.0f}ms")

                if stats.last_used:
                    lines.append(f"   Last: {stats.last_used.strftime('%H:%M:%S')}")

        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": "apis"},
                    {"text": "◀️ Back", "callback_data": "menu"},
                ],
            ]
        }

        await self.send_message("\n".join(lines), reply_markup=keyboard)

    async def send_trade_history(self, args: list | None = None) -> None:
        """Send recent trade history."""
        if not self._recent_trades:
            message = "📋 <b>Trade History</b>\n\nNo trades yet."
        else:
            message = "📋 <b>Recent Trades</b>\n"

            for trade in reversed(self._recent_trades[-10:]):
                profit = trade.get("profit", 0)
                emoji = "✅" if profit >= 0 else "❌"
                message += f"\n{emoji} {trade['market']}"
                message += f"\n   {trade['outcome']} | ${trade['size']:.2f} | ${profit:+.2f}\n"

        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": "trades"},
                    {"text": "◀️ Back", "callback_data": "menu"},
                ],
            ]
        }

        await self.send_message(message.strip(), reply_markup=keyboard)

    async def send_strategy_menu(self, args: list | None = None) -> None:
        """Send strategy control menu."""
        message = "🎯 <b>Strategy Control</b>\n"

        if self._strategy_manager:
            strategies = self._strategy_manager.get_all_strategies()

            for name, strategy in strategies.items():
                emoji = "🟢" if strategy.is_running else "🔴"
                stats = strategy.stats
                message += f"\n{emoji} <b>{name}</b>"
                message += f"\n   P&L: ${stats.realized_pnl:.2f} | Trades: {stats.trades_total}"
                message += f"\n   Exposure: ${strategy.get_exposure():.2f}\n"

            # Build keyboard with toggle buttons
            buttons = []
            for name, strategy in strategies.items():
                if strategy.is_running:
                    buttons.append(
                        {"text": f"⏸️ {name}", "callback_data": f"pause_strat_{name}"}
                    )
                else:
                    buttons.append(
                        {"text": f"▶️ {name}", "callback_data": f"start_strat_{name}"}
                    )

            keyboard = {
                "inline_keyboard": [
                    buttons[:2],  # First row
                    buttons[2:4] if len(buttons) > 2 else [],  # Second row
                    [
                        {"text": "▶️ Start All", "callback_data": "start_all_strats"},
                        {"text": "⏹️ Stop All", "callback_data": "stop_all_strats"},
                    ],
                    [{"text": "◀️ Back", "callback_data": "menu"}],
                ]
            }
        else:
            message += "\n<i>No strategy manager available.</i>"
            keyboard = {"inline_keyboard": [[{"text": "◀️ Back", "callback_data": "menu"}]]}

        await self.send_message(message.strip(), reply_markup=keyboard)

    async def send_pnl_report(self, args: list | None = None) -> None:
        """Send P&L report."""
        pnl_emoji = "📈" if self._info.realized_pnl >= 0 else "📉"
        daily_emoji = "📈" if self._info.daily_pnl >= 0 else "📉"

        message = f"""
💰 <b>P&L Report</b>

{pnl_emoji} <b>Total P&L:</b> ${self._info.realized_pnl:+.2f}
{daily_emoji} <b>Today:</b> ${self._info.daily_pnl:+.2f}
📊 <b>Unrealized:</b> ${self._info.unrealized_pnl:+.2f}

💰 <b>Bankroll:</b> ${self._info.bankroll:.2f}
📈 <b>Return:</b> {(self._info.realized_pnl / max(self._info.bankroll, 1) * 100):.2f}%

<b>Trade Stats:</b>
• Total: {self._info.actions.trades}
• Won: {self._info.actions.trades_success}
• Lost: {self._info.actions.trades_failed}
"""
        win_rate = (
            self._info.actions.trades_success / max(self._info.actions.trades, 1) * 100
        )
        message += f"• Win Rate: {win_rate:.1f}%"

        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": "pnl"},
                    {"text": "◀️ Back", "callback_data": "menu"},
                ],
            ]
        }

        await self.send_message(message.strip(), reply_markup=keyboard)

    async def send_health_check(self, args: list | None = None) -> None:
        """Send health check report."""
        lines = ["💊 <b>System Health</b>\n"]

        # Bot status
        bot_health = "🟢" if self._info.state == BotState.RUNNING else "🟡"
        lines.append(f"{bot_health} Bot: {self._info.state.value}")

        # Error status
        if self._info.error_count > 10:
            lines.append(f"🔴 Errors: {self._info.error_count} (High)")
        elif self._info.error_count > 0:
            lines.append(f"🟡 Errors: {self._info.error_count}")
        else:
            lines.append("🟢 Errors: None")

        # API health
        lines.append("\n<b>APIs:</b>")
        for api_name, stats in self._api_stats.items():
            if stats.requests > 0:
                health = "🟢" if stats.is_healthy else "🔴"
                lines.append(f"  {health} {api_name}")

        # Memory/performance (placeholder)
        lines.append("\n<b>Performance:</b>")
        lines.append("  🟢 Memory: Normal")
        lines.append("  🟢 Latency: Normal")

        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": "health"},
                    {"text": "◀️ Back", "callback_data": "menu"},
                ],
            ]
        }

        await self.send_message("\n".join(lines), reply_markup=keyboard)

    async def send_error_log(self, args: list | None = None) -> None:
        """Send error log."""
        # First, clean up old errors
        self._cleanup_old_errors()

        message = "⚠️ <b>Error Log</b>\n"
        message += f"\nErrors (last 30min): {self._info.error_count}\n"
        message += f"Total All-time: {self._info.total_errors_all_time}\n"

        if self._info.critical_errors:
            message += "\n<b>Critical Errors:</b>\n"
            for error in self._info.critical_errors[-5:]:
                message += f"\n• {error[:100]}"
        else:
            message += "\n<i>No critical errors.</i>"

        if self._info.last_error:
            message += f"\n\n<b>Last Error:</b>\n{self._info.last_error[:200]}"

        keyboard = {
            "inline_keyboard": [[{"text": "◀️ Back", "callback_data": "menu"}]]
        }

        await self.send_message(message.strip(), reply_markup=keyboard)

    async def send_config(self, args: list | None = None) -> None:
        """Send current configuration."""
        if self._bot_instance and hasattr(self._bot_instance, "settings"):
            settings = self._bot_instance.settings
            message = f"""
⚙️ <b>Configuration</b>

<b>Trading:</b>
• Max Position: {settings.max_position_pct:.0%}
• Max Exposure: {settings.max_exposure_pct:.0%}
• Min Confidence: {settings.min_confidence:.0%}
• Kelly Fraction: {settings.kelly_fraction}

<b>Arbitrage:</b>
• Enabled: {'Yes' if settings.arb_enabled else 'No'}
• Min Spread: {settings.arb_min_spread:.1%}
• Max Position: ${settings.arb_max_position:.0f}

<b>Risk:</b>
• Drawdown Pause: {settings.drawdown_pause_pct:.0%}
• Daily Trade Limit: {settings.max_daily_trades}
"""
        else:
            message = "⚙️ <b>Configuration</b>\n\nSettings not available."

        keyboard = {
            "inline_keyboard": [[{"text": "◀️ Back", "callback_data": "menu"}]]
        }

        await self.send_message(message.strip(), reply_markup=keyboard)

    async def send_help(self, args: list | None = None) -> None:
        """Send help message."""
        message = """
📖 <b>Bot Commands</b>

<b>Quick:</b>
/quick - Compact status
/menu - Main menu

<b>Status:</b>
/status - Full status
/stats - Detailed statistics
/pnl - P&L report
/trades - Trade history
/health - System health

<b>Control:</b>
/stop - Stop bot (terminates process)
/pause - Pause trading
/resume - Resume trading

<b>Strategies:</b>
/strategies - Manage strategies

<b>Risk & Monitoring:</b>
/risk - Risk limits status
/audit - Audit trail events
/resilience - API health & recovery

<b>Settings:</b>
/config - View configuration
/apis - API health
/errors - Error log
/reset - Reset all stats

<b>Other:</b>
/help - This message

<i>Use the menu buttons for easy navigation!</i>
<i>Stop command will fully terminate the process.</i>
"""
        keyboard = {"inline_keyboard": [[{"text": "🏠 Menu", "callback_data": "menu"}]]}

        await self.send_message(message.strip(), reply_markup=keyboard)

    async def handle_callback(self, callback_data: str) -> None:
        """Handle inline button callbacks."""
        handlers = {
            "menu": self.send_main_menu,
            "status": self.send_status,
            "stats": self.send_detailed_stats,
            "trades": self.send_trade_history,
            "apis": self.send_api_stats,
            "pnl": self.send_pnl_report,
            "health": self.send_health_check,
            "strategies": self.send_strategy_menu,
            "refresh": self.send_main_menu,
            "start": self.start_bot,
            "stop": self.stop_bot,
            "pause": self.pause_bot,
            "start_all_strats": self.start_all_strategies,
            "stop_all_strats": self.stop_all_strategies,
            "risk": self.send_risk_status,
            "audit": self.send_audit_events,
            "resilience": self.send_resilience_status,
        }

        # Handle strategy-specific callbacks
        if callback_data.startswith("start_strat_"):
            name = callback_data.replace("start_strat_", "")
            await self.start_strategy(name)
            return
        elif callback_data.startswith("pause_strat_"):
            name = callback_data.replace("pause_strat_", "")
            await self.pause_strategy(name)
            return
        elif callback_data.startswith("stop_strat_"):
            name = callback_data.replace("stop_strat_", "")
            await self.stop_strategy(name)
            return

        handler = handlers.get(callback_data)
        if handler:
            await handler()

    async def start_bot(self, args: list | None = None) -> None:
        """Start/resume the trading bot."""
        if self._info.state == BotState.RUNNING:
            await self.send_message("⚠️ Bot is already running!")
            return

        # If paused, just resume
        if self._info.state == BotState.PAUSED:
            await self.resume_bot()
            return

        self.update_bot_state(BotState.STARTING)
        await self.send_message("🚀 Starting bot...")

        # Clear shutdown event to allow running
        if self._bot_instance:
            if hasattr(self._bot_instance, "_shutdown_event"):
                self._bot_instance._shutdown_event.clear()
            if hasattr(self._bot_instance, "running"):
                self._bot_instance.running = True

        # Start strategy manager if available
        if self._strategy_manager:
            await self._strategy_manager.start_all()

        self.update_bot_state(BotState.RUNNING)
        await self.send_message("✅ Bot started successfully!")
        await self.send_main_menu()

    async def stop_bot(self, args: list | None = None) -> None:
        """Stop the trading bot completely and terminate the process."""
        import os
        import signal

        if self._info.state == BotState.STOPPED:
            await self.send_message("⚠️ Bot is already stopped!")
            return

        self.update_bot_state(BotState.STOPPING)
        await self.send_message("🛑 Stopping bot... Please wait.")

        # Stop all strategies first
        if self._strategy_manager:
            try:
                await self._strategy_manager.stop_all()
                await self.send_message("  ✓ Strategies stopped")
            except Exception as e:
                logger.warning("Error stopping strategies", error=str(e))

        # Request bot shutdown
        if self._bot_instance:
            if hasattr(self._bot_instance, "request_shutdown"):
                self._bot_instance.request_shutdown()

        self.update_bot_state(BotState.STOPPED)
        await self.send_message("✅ Bot stopped! Process will terminate in 3 seconds...")

        # Give time for message to send
        await asyncio.sleep(2)

        # Force terminate the process
        logger.info("Forcing process termination...")
        try:
            # Try graceful signal first
            os.kill(os.getpid(), signal.SIGTERM)
        except Exception:
            # Force exit if signal fails
            os._exit(0)

    async def pause_bot(self, args: list | None = None) -> None:
        """Pause trading (strategies continue running but don't execute)."""
        if self._info.state == BotState.STOPPED:
            await self.send_message("⚠️ Bot is stopped. Use Start to begin.")
            return

        if self._info.state == BotState.PAUSED:
            await self.send_message("⚠️ Trading is already paused!")
            return

        # Pause the bot instance
        if self._bot_instance and hasattr(self._bot_instance, "pause_trading"):
            self._bot_instance.pause_trading()

        # Pause all strategies
        if self._strategy_manager:
            for name in self._strategy_manager.get_all_strategies():
                self._strategy_manager.pause_strategy(name)

        self.update_bot_state(BotState.PAUSED)
        await self.send_message("⏸️ Trading paused - No new trades will be executed")
        await self.send_main_menu()

    async def resume_bot(self, args: list | None = None) -> None:
        """Resume trading after pause."""
        if self._info.state == BotState.STOPPED:
            await self.send_message("⚠️ Bot is stopped. Use Start first.")
            return

        if self._info.state == BotState.RUNNING:
            await self.send_message("⚠️ Bot is already running!")
            return

        # Resume the bot instance
        if self._bot_instance and hasattr(self._bot_instance, "resume_trading"):
            self._bot_instance.resume_trading()

        # Resume all strategies
        if self._strategy_manager:
            for name in self._strategy_manager.get_all_strategies():
                self._strategy_manager.resume_strategy(name)

        self.update_bot_state(BotState.RUNNING)
        await self.send_message("▶️ Trading resumed - Bot is now active")
        await self.send_main_menu()

    async def start_strategy(self, name: str) -> None:
        """Start a specific strategy."""
        if self._strategy_manager:
            success = await self._strategy_manager.start_strategy(name)
            if success:
                await self.send_message(f"✅ Started {name}")
            else:
                await self.send_message(f"❌ Failed to start {name}")
        await self.send_strategy_menu()

    async def stop_strategy(self, name: str) -> None:
        """Stop a specific strategy."""
        if self._strategy_manager:
            success = await self._strategy_manager.stop_strategy(name)
            if success:
                await self.send_message(f"✅ Stopped {name}")
            else:
                await self.send_message(f"❌ Failed to stop {name}")
        await self.send_strategy_menu()

    async def pause_strategy(self, name: str) -> None:
        """Pause a specific strategy."""
        if self._strategy_manager:
            success = self._strategy_manager.pause_strategy(name)
            if success:
                await self.send_message(f"⏸️ Paused {name}")
        await self.send_strategy_menu()

    async def start_all_strategies(self, args: list | None = None) -> None:
        """Start all strategies."""
        if self._strategy_manager:
            await self._strategy_manager.start_all()
            await self.send_message("✅ Started all strategies")
        await self.send_strategy_menu()

    async def stop_all_strategies(self, args: list | None = None) -> None:
        """Stop all strategies."""
        if self._strategy_manager:
            await self._strategy_manager.stop_all()
            await self.send_message("✅ Stopped all strategies")
        await self.send_strategy_menu()

    async def send_startup_message(self, args: list | None = None) -> None:
        """Send startup message."""
        message = """
🤖 <b>Polymarket Trading Bot</b>

✅ Bot is online and ready!

<b>Strategies Available:</b>
• News Trading
• Single-Market Arbitrage
• Multi-Market Arbitrage
• Spread Farming
• Market Making
• Resolution Farming
• Whale Copy Trading
• Dip Buying

Use /menu for controls or tap below:
"""
        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "📊 Status", "callback_data": "status"},
                    {"text": "🎯 Strategies", "callback_data": "strategies"},
                ],
                [{"text": "🏠 Main Menu", "callback_data": "menu"}],
            ]
        }

        await self.send_message(message.strip(), reply_markup=keyboard)

    async def send_trade_alert(
        self,
        market: str,
        outcome: str,
        size: float,
        price: float,
        strategy: str,
        profit: float = 0,
    ) -> None:
        """Send trade alert notification."""
        emoji = "🎯" if not self._info.mode == "SIMULATION" else "🎮"
        profit_emoji = "✅" if profit >= 0 else "❌"

        message = f"""
{emoji} <b>Trade Executed</b>

<b>Strategy:</b> {strategy}
<b>Market:</b> {market[:60]}
<b>Outcome:</b> {outcome}
<b>Size:</b> ${size:.2f}
<b>Price:</b> ${price:.3f}
{profit_emoji} <b>P&L:</b> ${profit:+.2f}

<i>{self._info.mode}</i>
"""
        await self.send_message(message.strip())

    async def send_alert(self, title: str, message: str, level: str = "info") -> None:
        """Send a general alert."""
        emoji = {"info": "ℹ️", "warning": "⚠️", "error": "🚨", "success": "✅"}.get(
            level, "ℹ️"
        )

        await self.send_message(f"{emoji} <b>{title}</b>\n\n{message}")

    def get_info(self) -> BotInfo:
        """Get current bot info."""
        return self._info

    async def reset_stats(self, args: list | None = None) -> None:
        """Reset all statistics."""
        # Reset API stats
        for api_name in self._api_stats:
            self._api_stats[api_name] = APIStats(name=api_name)

        # Reset action stats
        self._info.actions = ActionStats()

        # Reset error tracking (use the dedicated method)
        self.reset_error_count()
        self._info.critical_errors = []

        # Clear recent trades
        self._recent_trades = []

        await self.send_message("🔄 All statistics have been reset!")
        await self.send_main_menu()

    async def send_quick_status(self, args: list | None = None) -> None:
        """Send a compact quick status update."""
        state_emoji = {
            BotState.RUNNING: "🟢",
            BotState.PAUSED: "🟡",
            BotState.STOPPED: "🔴",
        }.get(self._info.state, "⚪")

        mode_emoji = "🎮" if self._info.mode == "SIMULATION" else "💰"
        pnl_emoji = "📈" if self._info.realized_pnl >= 0 else "📉"

        message = (
            f"{state_emoji} {self._info.state.value.upper()} | "
            f"{mode_emoji} {self._info.mode}\n"
            f"{pnl_emoji} P&L: ${self._info.realized_pnl:+.2f} | "
            f"Today: ${self._info.daily_pnl:+.2f}\n"
            f"📊 Exposure: {self._info.exposure_pct:.1%} | "
            f"Trades: {self._info.actions.trades}\n"
            f"⏱️ {self._info.get_uptime_str()}"
        )

        await self.send_message(message)

    async def send_periodic_update(self) -> None:
        """Send periodic status update (call from main loop)."""
        # Only send if there's activity to report
        if self._info.actions.trades > 0 or self._info.realized_pnl != 0:
            pnl_emoji = "📈" if self._info.daily_pnl >= 0 else "📉"
            message = (
                f"📊 <b>Periodic Update</b>\n\n"
                f"{pnl_emoji} Today: ${self._info.daily_pnl:+.2f}\n"
                f"📋 Trades: {self._info.actions.trades}\n"
                f"💼 Exposure: {self._info.exposure_pct:.1%}"
            )
            await self.send_message(message)

    async def send_risk_status(self, args: list | None = None) -> None:
        """Send risk enforcer status."""
        if not self._bot_instance or not hasattr(self._bot_instance, "risk_enforcer"):
            await self.send_message("⚠️ Risk enforcer not available")
            return

        risk_enforcer = self._bot_instance.risk_enforcer
        if not risk_enforcer:
            await self.send_message("⚠️ Risk enforcer not initialized")
            return

        status = risk_enforcer.get_risk_status()
        daily = status.get("daily_stats", {})

        exposure_pct = status.get("exposure_pct", 0)
        max_exposure = status.get("max_exposure_pct", 70)
        exposure_bar = self._create_progress_bar(exposure_pct, max_exposure)

        message = f"""
🛡️ <b>Risk Status</b>

<b>Capital:</b>
💰 Balance: ${status.get('balance', 0):.2f}
📊 Exposure: ${status.get('exposure', 0):.2f} ({exposure_pct:.1f}%)
{exposure_bar}

<b>Limits:</b>
• Max Position: {status.get('max_position_pct', 0):.0f}%
• Max Exposure: {max_exposure:.0f}%
• Drawdown Pause: {status.get('drawdown_pause_pct', 0):.0f}%
• Open Positions: {status.get('open_positions', 0)}

<b>Daily Activity:</b>
• Trades: {daily.get('trades_count', 0)}/{daily.get('max_daily_trades', 20)}
• Remaining: {daily.get('trades_remaining', 0)}
• Markets: {daily.get('markets_traded', 0)}
• Volume: ${daily.get('total_volume_usd', 0):.2f}
• P&L: ${daily.get('realized_pnl', 0):+.2f}
"""

        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": "risk"},
                    {"text": "◀️ Back", "callback_data": "menu"},
                ],
            ]
        }

        await self.send_message(message.strip(), reply_markup=keyboard)

    def _create_progress_bar(self, current: float, max_val: float, width: int = 10) -> str:
        """Create a text progress bar."""
        if max_val <= 0:
            return "▱" * width
        ratio = min(current / max_val, 1.0)
        filled = int(ratio * width)
        empty = width - filled
        bar = "▰" * filled + "▱" * empty
        return f"[{bar}]"

    async def send_audit_events(self, args: list | None = None) -> None:
        """Send recent audit events."""
        if not self._bot_instance or not hasattr(self._bot_instance, "audit_trail"):
            await self.send_message("⚠️ Audit trail not available")
            return

        audit_trail = self._bot_instance.audit_trail
        if not audit_trail:
            await self.send_message("⚠️ Audit trail not initialized")
            return

        events = audit_trail.get_recent_events(limit=10)
        stats = audit_trail.get_stats()

        message = f"""
📋 <b>Audit Trail</b>

<b>Statistics:</b>
• Total Events: {stats.get('total_events', 0)}
• Since: {stats.get('oldest_event', 'N/A')[:10] if stats.get('oldest_event') else 'N/A'}

<b>Recent Events:</b>
"""
        if not events:
            message += "\n<i>No events recorded yet.</i>"
        else:
            for event in events[:8]:
                severity_emoji = {
                    "debug": "🔍",
                    "info": "ℹ️",
                    "warning": "⚠️",
                    "error": "🔴",
                    "critical": "🚨",
                }.get(event.severity.value, "•")

                time_str = event.timestamp.strftime("%H:%M:%S")
                msg = event.message[:40] + "..." if len(event.message) > 40 else event.message
                message += f"\n{severity_emoji} <code>{time_str}</code> {msg}"

        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": "audit"},
                    {"text": "◀️ Back", "callback_data": "menu"},
                ],
            ]
        }

        await self.send_message(message.strip(), reply_markup=keyboard)

    async def send_resilience_status(self, args: list | None = None) -> None:
        """Send resilience manager status."""
        if not self._bot_instance or not hasattr(self._bot_instance, "resilience_manager"):
            await self.send_message("⚠️ Resilience manager not available")
            return

        resilience_manager = self._bot_instance.resilience_manager
        if not resilience_manager:
            await self.send_message("⚠️ Resilience manager not initialized")
            return

        status = resilience_manager.get_status()
        stats = resilience_manager.get_stats()

        running_emoji = "🟢" if status.get("running") else "🔴"
        paused_emoji = "🟡" if status.get("paused") else "🟢"

        message = f"""
🔄 <b>Resilience Status</b>

<b>State:</b>
{running_emoji} Running: {'Yes' if status.get('running') else 'No'}
{paused_emoji} Paused: {'Yes' if status.get('paused') else 'No'}

<b>API Connections:</b>
"""
        reconnection_states = status.get("reconnection_states", {})
        for api_name, api_status in reconnection_states.items():
            connected = api_status.get("connected", False)
            emoji = "🟢" if connected else "🔴"
            attempts = api_status.get("attempt_count", 0)
            status_text = "Connected" if connected else f"Disconnected ({attempts} attempts)"
            message += f"{emoji} {api_name}: {status_text}\n"

        message += f"""
<b>Recovery Stats:</b>
• Total Reconnections: {stats.get('total_reconnections', 0)}
• Auto Pauses: {stats.get('total_auto_pauses', 0)}
• Auto Resumes: {stats.get('total_auto_resumes', 0)}
"""

        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": "resilience"},
                    {"text": "◀️ Back", "callback_data": "menu"},
                ],
            ]
        }

        await self.send_message(message.strip(), reply_markup=keyboard)
