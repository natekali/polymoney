# Polymoney Source Tree

## Directory Structure

```
polymoney/
├── src/
│   └── bot/
│       ├── __init__.py           # Package init
│       ├── main.py               # CLI entry point & TradingBot orchestrator
│       ├── backtest.py           # Strategy backtesting utilities
│       │
│       ├── config/
│       │   ├── __init__.py
│       │   └── settings.py       # Pydantic settings from .env
│       │
│       ├── core/
│       │   ├── __init__.py       # Core exports
│       │   ├── trader.py         # Trade execution via CLOB API
│       │   ├── arbitrage.py      # Arbitrage scanner & executor
│       │   ├── news_fetcher.py   # Multi-source news aggregation
│       │   ├── ai_decider.py     # DeepSeek AI trading decisions
│       │   ├── market_matcher.py # Semantic market matching
│       │   ├── capital_manager.py # Capital & compounding management
│       │   └── capital_scaler.py # Adaptive capital tier scaling
│       │
│       ├── strategies/
│       │   ├── __init__.py       # Strategy exports
│       │   ├── base.py           # BaseStrategy ABC
│       │   ├── manager.py        # StrategyManager orchestrator
│       │   ├── selector.py       # StrategySelector scoring
│       │   ├── spread_farming.py # Micro-spread trading
│       │   ├── market_making.py  # Two-sided quote strategy
│       │   ├── resolution_farming.py # Near-resolved markets
│       │   ├── whale_copy.py     # Copy successful traders
│       │   ├── multi_arb.py      # Multi-market arbitrage
│       │   └── dip_buying.py     # Buy price dips
│       │
│       └── utils/
│           ├── __init__.py
│           ├── embeddings.py     # Sentence-transformers similarity
│           ├── kelly.py          # Kelly criterion sizing
│           ├── portfolio.py      # Portfolio tracking & analytics
│           ├── notifications.py  # Trade alert system
│           ├── telegram_manager.py # Telegram bot control
│           └── redis_cache.py    # Redis state persistence
│
├── tests/
│   ├── __init__.py
│   ├── conftest.py              # Pytest fixtures
│   ├── test_ai_decider.py
│   ├── test_arbitrage.py
│   ├── test_embeddings.py
│   ├── test_kelly.py
│   ├── test_market_matcher.py
│   ├── test_news_fetcher.py
│   ├── test_portfolio.py
│   ├── test_strategies.py
│   ├── test_telegram_manager.py
│   └── test_trader.py
│
├── docs/
│   ├── architecture.md          # System architecture
│   ├── api-reference.md         # API documentation
│   ├── data-models.md           # Data model reference
│   ├── source-tree.md           # This file
│   └── index.md                 # Documentation index
│
├── _bmad-output/                # BMad workflow artifacts
│   └── planning-artifacts/
│       └── bmm-workflow-status.yaml
│
├── .env.example                 # Environment template
├── pyproject.toml               # Package config & dependencies
├── requirements.txt             # Dependencies (generated)
├── CLAUDE.md                    # AI assistant instructions
├── README.md                    # Project overview
├── QUICKSTART.md                # Getting started guide
├── PRODUCTION_READY.md          # Production checklist
└── SETUP.md                     # Detailed setup instructions
```

## Module Details

### Entry Point

| File | Lines | Description |
|------|-------|-------------|
| `src/bot/main.py` | ~2050 | CLI entry point, TradingBot class, signal handlers |

### Core Modules

| File | Lines | Key Classes | Purpose |
|------|-------|-------------|---------|
| `trader.py` | ~877 | `Position`, `TradeResult`, `Trader` | CLOB trade execution, position management |
| `arbitrage.py` | ~1076 | `ArbitrageOpportunity`, `ArbitrageScanner`, `ArbitrageExecutor`, `ArbitrageBot` | Arbitrage detection and atomic execution |
| `news_fetcher.py` | ~844 | `NewsItem`, `NewsFetcher` | Multi-source news aggregation with rotation |
| `ai_decider.py` | ~326 | `TradingDecision`, `AIDecider` | DeepSeek AI decision engine |
| `market_matcher.py` | ~483 | `Market`, `MatchResult`, `MarketMatcher` | Semantic market matching |
| `capital_manager.py` | ~572 | `CapitalState`, `CapitalManager` | Balance management, compounding |

### Strategy Modules

| File | Lines | Strategy | Capital Turnover |
|------|-------|----------|------------------|
| `base.py` | ~400 | `BaseStrategy` ABC | - |
| `manager.py` | ~539 | `StrategyManager` | - |
| `resolution_farming.py` | - | `ResolutionFarmingStrategy` | Fast (hours) |
| `spread_farming.py` | - | `SpreadFarmingStrategy` | Fast (minutes) |
| `market_making.py` | - | `MarketMakingStrategy` | Medium |
| `multi_arb.py` | - | `MultiMarketArbStrategy` | Medium |
| `whale_copy.py` | - | `WhaleCopyStrategy` | Slow |
| `dip_buying.py` | - | `DipBuyingStrategy` | Slow |

### Utility Modules

| File | Lines | Key Classes | Purpose |
|------|-------|-------------|---------|
| `embeddings.py` | ~125 | - | Sentence-transformers similarity |
| `kelly.py` | ~76 | - | Kelly criterion position sizing |
| `portfolio.py` | ~255 | `Trade`, `PortfolioStats`, `Portfolio` | P&L tracking, analytics |
| `notifications.py` | ~253 | `TradeAlert`, `TelegramNotifier`, `NotificationManager` | Alert system |
| `telegram_manager.py` | ~1329 | `BotState`, `BotInfo`, `TelegramBotManager` | Full Telegram control |
| `redis_cache.py` | - | `RedisCache` | State persistence |

### Configuration

| File | Lines | Classes | Purpose |
|------|-------|---------|---------|
| `settings.py` | ~155 | `Settings` | Pydantic settings from environment |

## Code Statistics

| Metric | Count |
|--------|-------|
| Total Python Files | ~25 |
| Total Lines of Code | ~8,500+ |
| Core Module Lines | ~4,000+ |
| Strategy Module Lines | ~1,500+ |
| Utility Module Lines | ~2,000+ |
| Test Files | 11 |
| Tests Passing | 101 |

## Key Imports

### External Dependencies

```python
# Async
import asyncio
import aiohttp

# API Clients
from py_clob_client.client import ClobClient
from openai import OpenAI

# Data
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from dataclasses import dataclass, field

# ML
from sentence_transformers import SentenceTransformer
import numpy as np

# Utilities
import structlog
from tenacity import retry, stop_after_attempt, wait_exponential
```

### Internal Imports

```python
# Core components
from bot.core import (
    NewsFetcher,
    MarketMatcher,
    AIDecider,
    Trader,
    ArbitrageScanner,
    ArbitrageExecutor,
    CapitalManager,
)

# Strategies
from bot.strategies import (
    BaseStrategy,
    StrategyConfig,
    StrategyManager,
    SpreadFarmingStrategy,
    MarketMakingStrategy,
    ResolutionFarmingStrategy,
    WhaleCopyStrategy,
    MultiMarketArbStrategy,
    DipBuyingStrategy,
)

# Utilities
from bot.utils.portfolio import Portfolio, Trade
from bot.utils.notifications import NotificationManager, TradeAlert
from bot.utils.telegram_manager import TelegramBotManager, BotState
from bot.utils.embeddings import compute_similarity, batch_similarities
from bot.utils.kelly import kelly_from_market_price
```

## File Dependencies Graph

```
main.py
├── config/settings.py
├── core/
│   ├── trader.py ──────────── utils/kelly.py
│   │                          utils/redis_cache.py
│   ├── arbitrage.py
│   ├── news_fetcher.py
│   ├── ai_decider.py
│   ├── market_matcher.py ──── utils/embeddings.py
│   └── capital_manager.py
├── strategies/
│   ├── manager.py ─────────── base.py
│   ├── spread_farming.py ──── base.py
│   ├── market_making.py ───── base.py
│   ├── resolution_farming.py ─ base.py
│   ├── whale_copy.py ──────── base.py
│   ├── multi_arb.py ───────── base.py
│   └── dip_buying.py ──────── base.py
└── utils/
    ├── portfolio.py
    ├── notifications.py
    └── telegram_manager.py ── strategies/manager.py
```
