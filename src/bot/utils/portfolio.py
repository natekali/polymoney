"""Portfolio tracking and analytics."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import structlog

logger = structlog.get_logger()


@dataclass
class Trade:
    """Record of a single trade."""

    id: str
    market_id: str
    market_question: str
    outcome: str
    side: str  # "buy" or "sell"
    size_usd: float
    price: float
    shares: float
    timestamp: datetime
    simulated: bool = True
    pnl: float | None = None  # Set when position is closed
    closed_at: datetime | None = None


@dataclass
class PortfolioStats:
    """Portfolio performance statistics."""

    total_trades: int
    winning_trades: int
    losing_trades: int
    open_positions: int
    win_rate: float
    total_pnl: float
    realized_pnl: float
    unrealized_pnl: float
    max_drawdown: float
    current_drawdown: float
    sharpe_ratio: float
    avg_win: float
    avg_loss: float
    profit_factor: float
    best_trade: float
    worst_trade: float
    current_bankroll: float
    peak_bankroll: float


class Portfolio:
    """Tracks portfolio performance and analytics."""

    def __init__(self, initial_bankroll: float = 1000.0) -> None:
        self.initial_bankroll = initial_bankroll
        self.current_bankroll = initial_bankroll
        self.peak_bankroll = initial_bankroll
        self.trades: list[Trade] = []
        self.daily_returns: list[float] = []
        self._last_day: str = ""

    def record_trade(self, trade: Trade) -> None:
        """Record a new trade."""
        self.trades.append(trade)
        logger.info(
            "Trade recorded",
            market=trade.market_question[:30],
            outcome=trade.outcome,
            size=f"${trade.size_usd:.2f}",
        )

    def close_position(
        self,
        market_id: str,
        exit_price: float,
        exit_shares: float,
    ) -> float:
        """Close a position and calculate P&L.

        Returns:
            Realized P&L from the position.
        """
        # Find the open trade for this market
        open_trade = None
        for trade in reversed(self.trades):
            if trade.market_id == market_id and trade.pnl is None:
                open_trade = trade
                break

        if not open_trade:
            logger.warning("No open trade found for market", market_id=market_id)
            return 0.0

        # Calculate P&L
        # For a YES bet: profit if exit_price > entry_price
        entry_value = open_trade.shares * open_trade.price
        exit_value = exit_shares * exit_price
        pnl = exit_value - entry_value

        # Update trade
        open_trade.pnl = pnl
        open_trade.closed_at = datetime.now(timezone.utc)

        # Update bankroll
        self.current_bankroll += pnl
        if self.current_bankroll > self.peak_bankroll:
            self.peak_bankroll = self.current_bankroll

        # Track daily return
        self._track_daily_return(pnl)

        logger.info(
            "Position closed",
            market_id=market_id[:8],
            pnl=f"${pnl:.2f}",
            bankroll=f"${self.current_bankroll:.2f}",
        )

        return pnl

    def _track_daily_return(self, pnl: float) -> None:
        """Track returns by day for Sharpe calculation."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self._last_day:
            if self._last_day:  # Not first trade
                self.daily_returns.append(0.0)
            self._last_day = today

        if self.daily_returns:
            self.daily_returns[-1] += pnl
        else:
            self.daily_returns.append(pnl)

    def get_stats(self) -> PortfolioStats:
        """Calculate portfolio statistics."""
        closed_trades = [t for t in self.trades if t.pnl is not None]
        open_trades = [t for t in self.trades if t.pnl is None]

        wins = [t for t in closed_trades if t.pnl and t.pnl > 0]
        losses = [t for t in closed_trades if t.pnl and t.pnl < 0]

        total_wins = sum(t.pnl for t in wins) if wins else 0.0
        total_losses = abs(sum(t.pnl for t in losses)) if losses else 0.0

        win_rate = len(wins) / len(closed_trades) if closed_trades else 0.0
        avg_win = total_wins / len(wins) if wins else 0.0
        avg_loss = total_losses / len(losses) if losses else 0.0
        profit_factor = total_wins / total_losses if total_losses > 0 else float("inf")

        realized_pnl = sum(t.pnl for t in closed_trades if t.pnl) or 0.0
        unrealized_pnl = sum(t.size_usd * 0.1 for t in open_trades)  # Estimate

        # Calculate Sharpe ratio (annualized)
        sharpe = self._calculate_sharpe()

        # Calculate max drawdown
        max_dd = self._calculate_max_drawdown()
        current_dd = 1 - (self.current_bankroll / self.peak_bankroll) if self.peak_bankroll > 0 else 0

        best = max((t.pnl for t in closed_trades if t.pnl), default=0.0)
        worst = min((t.pnl for t in closed_trades if t.pnl), default=0.0)

        return PortfolioStats(
            total_trades=len(self.trades),
            winning_trades=len(wins),
            losing_trades=len(losses),
            open_positions=len(open_trades),
            win_rate=win_rate,
            total_pnl=realized_pnl + unrealized_pnl,
            realized_pnl=realized_pnl,
            unrealized_pnl=unrealized_pnl,
            max_drawdown=max_dd,
            current_drawdown=current_dd,
            sharpe_ratio=sharpe,
            avg_win=avg_win,
            avg_loss=avg_loss,
            profit_factor=profit_factor,
            best_trade=best,
            worst_trade=worst,
            current_bankroll=self.current_bankroll,
            peak_bankroll=self.peak_bankroll,
        )

    def _calculate_sharpe(self, risk_free_rate: float = 0.05) -> float:
        """Calculate annualized Sharpe ratio."""
        if len(self.daily_returns) < 2:
            return 0.0

        import statistics

        try:
            mean_return = statistics.mean(self.daily_returns)
            std_return = statistics.stdev(self.daily_returns)

            if std_return == 0:
                return 0.0

            # Annualize (252 trading days)
            daily_rf = risk_free_rate / 252
            sharpe = (mean_return - daily_rf) / std_return * (252 ** 0.5)
            return sharpe
        except Exception:
            return 0.0

    def _calculate_max_drawdown(self) -> float:
        """Calculate maximum drawdown from trade history."""
        if not self.trades:
            return 0.0

        peak = self.initial_bankroll
        max_dd = 0.0
        current = self.initial_bankroll

        for trade in self.trades:
            if trade.pnl is not None:
                current += trade.pnl
                if current > peak:
                    peak = current
                dd = (peak - current) / peak if peak > 0 else 0
                max_dd = max(max_dd, dd)

        return max_dd

    def get_open_positions(self) -> list[Trade]:
        """Get all open positions."""
        return [t for t in self.trades if t.pnl is None]

    def to_dict(self) -> dict[str, Any]:
        """Export portfolio data."""
        stats = self.get_stats()
        return {
            "stats": {
                "total_trades": stats.total_trades,
                "win_rate": f"{stats.win_rate:.1%}",
                "realized_pnl": f"${stats.realized_pnl:.2f}",
                "sharpe_ratio": f"{stats.sharpe_ratio:.2f}",
                "max_drawdown": f"{stats.max_drawdown:.1%}",
                "profit_factor": f"{stats.profit_factor:.2f}",
                "current_bankroll": f"${stats.current_bankroll:.2f}",
            },
            "recent_trades": [
                {
                    "market": t.market_question[:40],
                    "outcome": t.outcome,
                    "pnl": f"${t.pnl:.2f}" if t.pnl else "open",
                }
                for t in self.trades[-10:]
            ],
        }
