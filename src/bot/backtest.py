"""Backtesting framework for strategy validation."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import structlog

from bot.core.ai_decider import TradingDecision
from bot.core.market_matcher import Market
from bot.core.news_fetcher import NewsItem
from bot.utils.portfolio import Portfolio, Trade
from bot.utils.kelly import kelly_from_market_price

logger = structlog.get_logger()


@dataclass
class BacktestConfig:
    """Backtesting configuration."""

    initial_bankroll: float = 1000.0
    max_position_pct: float = 0.20
    max_exposure_pct: float = 0.70
    kelly_fraction: float = 1.0
    min_confidence: float = 0.70
    slippage_pct: float = 0.01  # 1% slippage simulation


@dataclass
class BacktestTrade:
    """A simulated historical trade."""

    news: NewsItem
    market: Market
    decision: TradingDecision
    entry_price: float
    exit_price: float  # Market resolution price (0 or 1)
    entry_time: datetime
    exit_time: datetime
    pnl: float = 0.0


@dataclass
class BacktestResult:
    """Results from a backtest run."""

    config: BacktestConfig
    start_date: datetime
    end_date: datetime
    trades: list[BacktestTrade]
    portfolio: Portfolio

    def summary(self) -> dict[str, Any]:
        """Generate backtest summary."""
        stats = self.portfolio.get_stats()
        duration = (self.end_date - self.start_date).days

        return {
            "duration_days": duration,
            "total_trades": len(self.trades),
            "final_bankroll": f"${stats.current_bankroll:.2f}",
            "total_return": f"{(stats.current_bankroll / self.config.initial_bankroll - 1):.1%}",
            "annualized_return": f"{((stats.current_bankroll / self.config.initial_bankroll) ** (365 / max(duration, 1)) - 1):.1%}" if duration > 0 else "N/A",
            "win_rate": f"{stats.win_rate:.1%}",
            "profit_factor": f"{stats.profit_factor:.2f}",
            "max_drawdown": f"{stats.max_drawdown:.1%}",
            "sharpe_ratio": f"{stats.sharpe_ratio:.2f}",
            "avg_win": f"${stats.avg_win:.2f}",
            "avg_loss": f"${stats.avg_loss:.2f}",
        }


class Backtester:
    """Backtesting engine for strategy validation."""

    def __init__(self, config: BacktestConfig | None = None) -> None:
        self.config = config or BacktestConfig()
        self.portfolio = Portfolio(self.config.initial_bankroll)
        self.trades: list[BacktestTrade] = []

    def run(
        self,
        historical_data: list[dict[str, Any]],
    ) -> BacktestResult:
        """Run backtest on historical data.

        Args:
            historical_data: List of {news, market, resolution} dicts.

        Returns:
            BacktestResult with performance metrics.
        """
        logger.info("Starting backtest", data_points=len(historical_data))

        start_date = datetime.now(timezone.utc)
        end_date = datetime.now(timezone.utc)

        for data in historical_data:
            try:
                trade = self._process_historical_event(data)
                if trade:
                    self.trades.append(trade)

                    # Update portfolio
                    self.portfolio.current_bankroll += trade.pnl
                    if self.portfolio.current_bankroll > self.portfolio.peak_bankroll:
                        self.portfolio.peak_bankroll = self.portfolio.current_bankroll

                    # Track dates
                    if trade.entry_time < start_date:
                        start_date = trade.entry_time
                    if trade.exit_time > end_date:
                        end_date = trade.exit_time

            except Exception as e:
                logger.warning("Failed to process historical event", error=str(e))

        logger.info(
            "Backtest complete",
            trades=len(self.trades),
            final_bankroll=f"${self.portfolio.current_bankroll:.2f}",
        )

        return BacktestResult(
            config=self.config,
            start_date=start_date,
            end_date=end_date,
            trades=self.trades,
            portfolio=self.portfolio,
        )

    def _process_historical_event(
        self, data: dict[str, Any]
    ) -> BacktestTrade | None:
        """Process a single historical event."""
        # Parse news
        news = NewsItem(
            id=data.get("news_id", ""),
            title=data.get("news_title", ""),
            description=data.get("news_description", ""),
            source=data.get("news_source", ""),
            published_at=datetime.fromisoformat(data.get("news_time", "")),
            url="",
            keywords=data.get("keywords", []),
        )

        # Parse market
        market = Market(
            id=data.get("market_id", ""),
            condition_id="",
            question=data.get("market_question", ""),
            description="",
            outcomes=["Yes", "No"],
            outcome_tokens=[],
            liquidity_usd=data.get("liquidity", 10000),
            volume_usd=data.get("volume", 0),
            end_date_iso=data.get("resolution_time", ""),
            current_prices={
                "Yes": data.get("yes_price", 0.5),
                "No": data.get("no_price", 0.5),
            },
        )

        # Parse decision (or simulate one)
        if "decision" in data:
            decision = TradingDecision(
                decision=data["decision"],
                confidence=data.get("confidence", 0.8),
                size_pct=data.get("size_pct", 0.1),
                rr_ratio=data.get("rr_ratio", 2.0),
                reason=data.get("reason", ""),
            )
        else:
            # Skip if no decision provided
            return None

        if decision.decision == "pass":
            return None

        # Calculate trade outcome
        resolution = data.get("resolution", None)  # 1 for Yes, 0 for No
        if resolution is None:
            return None

        entry_price = market.current_prices.get(
            "Yes" if decision.decision == "yes" else "No", 0.5
        )

        # Apply slippage
        entry_price *= (1 + self.config.slippage_pct)

        # Exit price is 1 if correct, 0 if wrong
        if decision.decision == "yes":
            exit_price = 1.0 if resolution == 1 else 0.0
        else:
            exit_price = 1.0 if resolution == 0 else 0.0

        # Calculate position size
        size_pct = min(decision.size_pct, self.config.max_position_pct)
        size_pct *= self.config.kelly_fraction
        size_pct *= decision.confidence

        position_usd = self.portfolio.current_bankroll * size_pct
        shares = position_usd / entry_price

        # Calculate P&L
        pnl = shares * (exit_price - entry_price)

        return BacktestTrade(
            news=news,
            market=market,
            decision=decision,
            entry_price=entry_price,
            exit_price=exit_price,
            entry_time=news.published_at,
            exit_time=datetime.fromisoformat(data.get("resolution_time", "")),
            pnl=pnl,
        )

    def load_data(self, filepath: str | Path) -> list[dict[str, Any]]:
        """Load historical data from JSON file."""
        with open(filepath) as f:
            return json.load(f)

    def save_results(self, result: BacktestResult, filepath: str | Path) -> None:
        """Save backtest results to JSON."""
        data = {
            "summary": result.summary(),
            "trades": [
                {
                    "news_title": t.news.title,
                    "market_question": t.market.question,
                    "decision": t.decision.decision,
                    "entry_price": t.entry_price,
                    "exit_price": t.exit_price,
                    "pnl": t.pnl,
                }
                for t in result.trades
            ],
        }
        with open(filepath, "w") as f:
            json.dump(data, f, indent=2, default=str)


def run_backtest(
    data_file: str,
    output_file: str | None = None,
    initial_bankroll: float = 1000.0,
) -> BacktestResult:
    """Convenience function to run a backtest."""
    config = BacktestConfig(initial_bankroll=initial_bankroll)
    backtester = Backtester(config)

    data = backtester.load_data(data_file)
    result = backtester.run(data)

    print("\n=== BACKTEST RESULTS ===")
    for key, value in result.summary().items():
        print(f"{key}: {value}")

    if output_file:
        backtester.save_results(result, output_file)
        print(f"\nResults saved to: {output_file}")

    return result
