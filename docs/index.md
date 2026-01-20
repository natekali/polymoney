# Polymoney Documentation Index

## Project Overview

**Polymoney** is a production-ready, dual-strategy trading bot for Polymarket prediction markets.

| Attribute | Value |
|-----------|-------|
| **Status** | Production Ready |
| **Tests** | 101 passing |
| **Language** | Python 3.11+ |
| **Architecture** | Async event-driven |
| **Primary Strategies** | News-based alpha + Arbitrage |

## Quick Links

### Getting Started
- [README.md](../README.md) - Project overview
- [QUICKSTART.md](../QUICKSTART.md) - Getting started guide
- [SETUP.md](../SETUP.md) - Detailed setup instructions
- [.env.example](../.env.example) - Environment configuration template

### Technical Documentation
- [Architecture](architecture.md) - System architecture and component details
- [API Reference](api-reference.md) - External and internal API documentation
- [Data Models](data-models.md) - Data structures and types
- [Source Tree](source-tree.md) - Codebase structure and file descriptions

### Operations
- [PRODUCTION_READY.md](../PRODUCTION_READY.md) - Production deployment checklist
- [CLAUDE.md](../CLAUDE.md) - AI assistant instructions

## Architecture Summary

```
                    +------------------+
                    |   TradingBot     |
                    |   (main.py)      |
                    +--------+---------+
                             |
         +-------------------+-------------------+
         |                   |                   |
+--------v--------+ +--------v--------+ +--------v--------+
|  News Trading   | |   Arbitrage     | |   Strategies    |
|                 | |                 | |   (6 types)     |
+-----------------+ +-----------------+ +-----------------+
         |                   |                   |
         +-------------------+-------------------+
                             |
                    +--------v---------+
                    |  Capital Manager |
                    |  + Risk Controls |
                    +------------------+
```

## Core Components

| Component | File | Purpose |
|-----------|------|---------|
| TradingBot | `src/bot/main.py` | Main orchestrator |
| Trader | `src/bot/core/trader.py` | Trade execution |
| ArbitrageBot | `src/bot/core/arbitrage.py` | Arbitrage scanner/executor |
| NewsFetcher | `src/bot/core/news_fetcher.py` | News aggregation |
| AIDecider | `src/bot/core/ai_decider.py` | AI trading decisions |
| MarketMatcher | `src/bot/core/market_matcher.py` | Market matching |
| CapitalManager | `src/bot/core/capital_manager.py` | Capital management |
| StrategyManager | `src/bot/strategies/manager.py` | Strategy orchestration |
| TelegramManager | `src/bot/utils/telegram_manager.py` | Bot control |

## Trading Strategies

| Strategy | Description | Turnover |
|----------|-------------|----------|
| News Alpha | AI-driven news-based trading | Variable |
| Single-Market Arb | YES+NO < $1 spreads | Fast |
| Resolution Farming | Buy 97-99% near resolution | Fast |
| Spread Farming | Micro-spread trades | Fast |
| Market Making | Two-sided quotes | Medium |
| Multi-Market Arb | Correlated market divergences | Medium |
| Whale Copy | Mirror successful traders | Slow |
| Dip Buying | Buy significant price drops | Slow |

## External APIs

| API | Purpose | Authentication |
|-----|---------|----------------|
| Polymarket CLOB | Trade execution | Wallet + API key |
| Gamma Markets | Market data | Public |
| DeepSeek AI | Trading decisions | API key |
| NewsAPI | News (primary) | API key |
| GNews | News (backup) | API key |
| NewsData.io | News (backup) | API key |
| Telegram | Bot control | Bot token |

## Risk Management

| Control | Setting | Default |
|---------|---------|---------|
| Max Position | `max_position_pct` | 20% |
| Max Exposure | `max_exposure_pct` | 70% |
| Drawdown Pause | `drawdown_pause_pct` | 40% |
| Daily Trade Limit | `max_daily_trades` | 20 |
| Per-Market Limit | `max_trades_per_market` | 3 |
| Min AI Confidence | `min_confidence` | 70% |
| Min Edge | `min_edge_pct` | 5% |

## Environment Variables

### Required
```bash
POLYGON_PRIVATE_KEY=0x...  # Polygon wallet
DEEPSEEK_API_KEY=...       # DeepSeek API
NEWS_API_KEY=...           # NewsAPI
```

### Optional
```bash
TELEGRAM_BOT_TOKEN=...     # Telegram bot
TELEGRAM_CHAT_ID=...       # Telegram chat
GNEWS_API_KEY=...          # GNews (backup)
NEWSDATA_API_KEY=...       # NewsData (backup)
```

## CLI Usage

```bash
# Simulation mode (default)
python -m bot.main --simulate

# Arbitrage only
python -m bot.main --simulate --arb

# All strategies
python -m bot.main --simulate --all

# Live trading (requires confirmation)
python -m bot.main --live
python -m bot.main --live --all
```

## Testing

```bash
# Run all tests
pytest tests/ -v

# Run specific test file
pytest tests/test_trader.py -v

# Run with coverage
pytest tests/ --cov=bot --cov-report=html
```

## Document Changelog

| Date | Version | Changes |
|------|---------|---------|
| 2026-01-07 | 1.0.0 | Initial documentation generation |

## Generated By

This documentation was generated by the BMad Method document-project workflow using exhaustive source scan mode.

---

*For questions or updates, refer to the source code or contact the maintainers.*
