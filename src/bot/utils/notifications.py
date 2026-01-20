"""Notification system for trade alerts."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import aiohttp
import structlog

if TYPE_CHECKING:
    from bot.core.market_matcher import Market
    from bot.core.ai_decider import TradingDecision
    from bot.utils.portfolio import PortfolioStats

logger = structlog.get_logger()


@dataclass
class TradeAlert:
    """Alert data for a trade."""

    market_question: str
    outcome: str
    size_usd: float
    price: float
    confidence: float
    reason: str
    timestamp: datetime
    simulated: bool = True


class Notifier(ABC):
    """Base class for notification providers."""

    @abstractmethod
    async def send_trade_alert(self, alert: TradeAlert) -> bool:
        """Send a trade alert notification."""
        pass

    @abstractmethod
    async def send_daily_summary(self, stats: PortfolioStats) -> bool:
        """Send daily performance summary."""
        pass

    @abstractmethod
    async def send_error_alert(self, error: str, context: str) -> bool:
        """Send error alert."""
        pass


class TelegramNotifier(Notifier):
    """Telegram bot notifications."""

    def __init__(self, bot_token: str, chat_id: str) -> None:
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.api_url = f"https://api.telegram.org/bot{bot_token}"
        self._session: aiohttp.ClientSession | None = None

    async def connect(self) -> None:
        """Initialize HTTP session."""
        self._session = aiohttp.ClientSession()

    async def disconnect(self) -> None:
        """Close HTTP session."""
        if self._session:
            try:
                await self._session.close()
                self._session = None
            except Exception as e:
                # Silently ignore disconnect errors
                pass

    async def _send_message(self, text: str, parse_mode: str = "HTML") -> bool:
        """Send a message to the configured chat."""
        if not self._session:
            await self.connect()

        try:
            url = f"{self.api_url}/sendMessage"
            data = {
                "chat_id": self.chat_id,
                "text": text,
                "parse_mode": parse_mode,
            }

            async with self._session.post(url, json=data) as resp:
                if resp.status == 200:
                    return True
                else:
                    logger.warning("Telegram send failed", status=resp.status)
                    return False
        except Exception as e:
            logger.warning("Telegram notification error", error=str(e))
            return False

    async def send_trade_alert(self, alert: TradeAlert) -> bool:
        """Send trade alert to Telegram."""
        emoji = "🎯" if not alert.simulated else "🎮"
        direction = "📈" if alert.outcome == "Yes" else "📉"

        message = f"""
{emoji} <b>Trade Alert</b> {direction}

<b>Market:</b> {alert.market_question[:100]}
<b>Outcome:</b> {alert.outcome}
<b>Size:</b> ${alert.size_usd:.2f}
<b>Price:</b> {alert.price:.2f}
<b>Confidence:</b> {alert.confidence:.0%}

<b>Reason:</b> {alert.reason[:200]}

<i>{"[SIMULATION]" if alert.simulated else "[LIVE]"}</i>
        """
        return await self._send_message(message.strip())

    async def send_daily_summary(self, stats: PortfolioStats) -> bool:
        """Send daily performance summary."""
        pnl_emoji = "🟢" if stats.realized_pnl >= 0 else "🔴"

        message = f"""
📊 <b>Daily Summary</b>

{pnl_emoji} <b>P&L:</b> ${stats.realized_pnl:+.2f}
💰 <b>Bankroll:</b> ${stats.current_bankroll:.2f}
📈 <b>Peak:</b> ${stats.peak_bankroll:.2f}

<b>Stats:</b>
• Trades: {stats.total_trades}
• Win Rate: {stats.win_rate:.1%}
• Sharpe: {stats.sharpe_ratio:.2f}
• Max DD: {stats.max_drawdown:.1%}
• Profit Factor: {stats.profit_factor:.2f}

<b>Best/Worst:</b>
• Best: ${stats.best_trade:+.2f}
• Worst: ${stats.worst_trade:+.2f}
        """
        return await self._send_message(message.strip())

    async def send_error_alert(self, error: str, context: str) -> bool:
        """Send error alert."""
        message = f"""
🚨 <b>Error Alert</b>

<b>Context:</b> {context}
<b>Error:</b> {error[:500]}

<i>Timestamp: {datetime.now(timezone.utc).isoformat()}</i>
        """
        return await self._send_message(message.strip())

    async def send_drawdown_alert(self, drawdown: float, threshold: float) -> bool:
        """Send drawdown warning."""
        message = f"""
⚠️ <b>Drawdown Alert</b>

Current drawdown: <b>{drawdown:.1%}</b>
Threshold: {threshold:.1%}

Trading has been PAUSED.
Manual intervention required to resume.
        """
        return await self._send_message(message.strip())


class ConsoleNotifier(Notifier):
    """Console/log notifications (for development)."""

    async def send_trade_alert(self, alert: TradeAlert) -> bool:
        """Log trade alert."""
        logger.info(
            "TRADE ALERT",
            market=alert.market_question[:50],
            outcome=alert.outcome,
            size=f"${alert.size_usd:.2f}",
            confidence=f"{alert.confidence:.0%}",
        )
        return True

    async def send_daily_summary(self, stats: PortfolioStats) -> bool:
        """Log daily summary."""
        logger.info(
            "DAILY SUMMARY",
            pnl=f"${stats.realized_pnl:+.2f}",
            bankroll=f"${stats.current_bankroll:.2f}",
            win_rate=f"{stats.win_rate:.1%}",
            sharpe=f"{stats.sharpe_ratio:.2f}",
        )
        return True

    async def send_error_alert(self, error: str, context: str) -> bool:
        """Log error alert."""
        logger.error("ERROR ALERT", context=context, error=error)
        return True


class NotificationManager:
    """Manages multiple notification providers."""

    def __init__(self) -> None:
        self.notifiers: list[Notifier] = []

    def add_notifier(self, notifier: Notifier) -> None:
        """Add a notification provider."""
        self.notifiers.append(notifier)

    async def disconnect_all(self) -> None:
        """Disconnect all notification providers."""
        for notifier in self.notifiers:
            if hasattr(notifier, "disconnect"):
                try:
                    await notifier.disconnect()
                except Exception as e:
                    logger.warning(
                        "Failed to disconnect notifier",
                        provider=type(notifier).__name__,
                        error=str(e),
                    )

    async def notify_trade(self, alert: TradeAlert) -> None:
        """Send trade alert to all providers."""
        for notifier in self.notifiers:
            try:
                await notifier.send_trade_alert(alert)
            except Exception as e:
                logger.warning(
                    "Notification failed", provider=type(notifier).__name__, error=str(e)
                )

    async def notify_summary(self, stats: PortfolioStats) -> None:
        """Send summary to all providers."""
        for notifier in self.notifiers:
            try:
                await notifier.send_daily_summary(stats)
            except Exception as e:
                logger.warning(
                    "Notification failed", provider=type(notifier).__name__, error=str(e)
                )

    async def notify_error(self, error: str, context: str) -> None:
        """Send error to all providers."""
        for notifier in self.notifiers:
            try:
                await notifier.send_error_alert(error, context)
            except Exception as e:
                logger.warning(
                    "Notification failed", provider=type(notifier).__name__, error=str(e)
                )
