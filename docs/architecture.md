# Polymoney Architecture Documentation

## Overview

Polymoney is a production-ready, dual-strategy trading bot for Polymarket prediction markets. It combines news-based alpha trading with arbitrage opportunities on 15-minute window markets.

**Status**: Production Ready (101 tests passing)

## System Architecture

```
+------------------+     +------------------+     +------------------+
|   News Sources   |     |   Polymarket     |     |   AI Service     |
|  (7 APIs)        |     |  (CLOB + Gamma)  |     |  (DeepSeek)      |
+--------+---------+     +--------+---------+     +--------+---------+
         |                        |                        |
         v                        v                        v
+--------+---------+     +--------+---------+     +--------+---------+
|   NewsFetcher    |     |     Trader       |     |    AIDecider     |
|                  |     |  ArbitrageBot    |     |                  |
+--------+---------+     +--------+---------+     +--------+---------+
         |                        |                        |
         +------------------------+------------------------+
                                  |
                    +-------------v--------------+
                    |        TradingBot          |
                    |      (main.py:68)          |
                    |   - Orchestration          |
                    |   - Risk Management        |
                    |   - Capital Management     |
                    +-------------+--------------+
                                  |
              +-------------------+-------------------+
              |                   |                   |
    +---------v--------+ +--------v--------+ +-------v---------+
    |  StrategyManager | | CapitalManager  | | TelegramManager |
    |  (6 strategies)  | | (Compounding)   | | (Control)       |
    +------------------+ +-----------------+ +-----------------+
```

## Core Components

### 1. TradingBot (`src/bot/main.py:68`)
Main orchestrator that coordinates all trading activities.

**Responsibilities:**
- Event loop management (async/await)
- Component lifecycle (connect/disconnect)
- Risk limit enforcement
- Strategy coordination
- Signal handling for graceful shutdown

**Key Methods:**
- `start()` - Initialize and start main loop
- `_run_loop()` - Main event loop (line 971)
- `_news_tick()` - News trading iteration (line 1459)
- `_arbitrage_tick()` - Arbitrage scan/execute (line 1157)
- `_manage_positions()` - Position monitoring (line 338)

### 2. Trader (`src/bot/core/trader.py`)
Executes trades via Polymarket CLOB API.

**Key Classes:**
- `Position` - Tracks open positions with entry price, shares
- `TradeResult` - Trade execution result with order ID, fills
- `Trader` - Main trade execution engine

**Features:**
- Kelly criterion position sizing
- Drawdown protection (40% pause threshold)
- Exposure limits (70% max)
- Redis state persistence
- Take-profit/stop-loss execution

### 3. ArbitrageBot (`src/bot/core/arbitrage.py`)
Scans and executes arbitrage on 15-minute window markets.

**Key Classes:**
- `ArbitrageOpportunity` - Detected spread opportunity
- `ArbitragePosition` - Active arbitrage position
- `ArbitrageScanner` - Market scanning for spreads
- `ArbitrageExecutor` - Atomic execution with rollback
- `ArbitrageBot` - Combined scanner + executor

**Execution Flow:**
1. Scan for YES + NO price < $1.00
2. Calculate expected profit after fees
3. Submit both orders atomically
4. Rollback on partial fill failure
5. Track positions until resolution

### 4. NewsFetcher (`src/bot/core/news_fetcher.py`)
Multi-source news aggregation with automatic failover.

**Supported Sources:**
1. NewsAPI (primary)
2. GNews
3. NewsData.io
4. Currents API
5. TheNewsAPI
6. MediaStack
7. WorldNewsAPI

**Features:**
- Automatic source rotation on rate limits
- 24-hour standby periods for exhausted sources
- Deduplication with LRU cache
- Keyword extraction for matching
- Parallel fetching

### 5. AIDecider (`src/bot/core/ai_decider.py`)
DeepSeek AI-powered trading decisions.

**Key Class:** `AIDecider`

**Decision Output:**
```python
@dataclass
class TradingDecision:
    decision: str      # "yes", "no", "pass"
    confidence: float  # 0.0 - 1.0
    reason: str        # Chain-of-thought explanation
```

**Features:**
- Chain-of-thought prompting
- JSON response parsing with retry
- Edge estimation vs market price
- Minimum confidence threshold (70%)

### 6. MarketMatcher (`src/bot/core/market_matcher.py`)
Matches news to relevant Polymarket markets.

**Matching Strategies:**
1. **Semantic Similarity** - sentence-transformers embeddings
2. **Keyword Matching** - exact term overlap

**Features:**
- 5-minute market cache with auto-refresh
- Short-term market boost (faster capital rotation)
- Liquidity filtering
- Max market hours filter (72h default)

### 7. CapitalManager (`src/bot/core/capital_manager.py`)
Autonomous capital management and compounding.

**Features:**
- Real-time balance fetching from Polymarket
- Dynamic position sizing based on performance
- Profit compounding after threshold
- Strategy performance tracking
- Auto-disable losing strategies

## Strategy System

### Base Strategy (`src/bot/strategies/base.py`)

All strategies extend `BaseStrategy`:

```python
class BaseStrategy(ABC):
    name: str
    description: str

    async def initialize(self) -> None: ...
    async def cleanup(self) -> None: ...
    async def scan(self) -> list[dict]: ...
    async def execute(self, opportunity: dict) -> StrategyResult: ...
    async def tick(self) -> list[StrategyResult]: ...
```

### Available Strategies

| Strategy | Description | Turnover |
|----------|-------------|----------|
| `ResolutionFarmingStrategy` | Buy 97-99% outcomes near resolution | Fast |
| `SpreadFarmingStrategy` | Micro-spread trades (1-3 cents) | Fast |
| `MarketMakingStrategy` | Two-sided quotes, capture spreads | Medium |
| `MultiMarketArbStrategy` | Correlated market divergences | Medium |
| `WhaleCopyStrategy` | Mirror successful traders | Slow |
| `DipBuyingStrategy` | Buy significant price drops | Slow |

### Strategy Manager (`src/bot/strategies/manager.py`)

Orchestrates all strategies with:
- Concurrent execution via asyncio tasks
- Exposure limits per strategy
- Adaptive rebalancing based on win rates
- Result aggregation for notifications

## Data Flow

### News Trading Flow

```
NewsAPI/GNews/etc --> NewsFetcher --> NewsItem
                                          |
                                          v
                                    MarketMatcher
                                          |
                                          v
                                    Market (matched)
                                          |
                                          v
                                      AIDecider
                                          |
                                          v
                                  TradingDecision
                                          |
                                          v
                                       Trader
                                          |
                                          v
                                    TradeResult
```

### Arbitrage Flow

```
Polymarket Gamma API --> ArbitrageScanner --> ArbitrageOpportunity
                                                      |
                                                      v
                                              ArbitrageExecutor
                                                      |
                                      +---------------+---------------+
                                      |                               |
                                      v                               v
                               Buy YES Order                   Buy NO Order
                                      |                               |
                                      +---------------+---------------+
                                                      |
                                                      v
                                              ArbitragePosition
                                                      |
                                                      v
                                              Wait for Resolution
                                                      |
                                                      v
                                                Realized Profit
```

## Configuration

### Settings (`src/bot/config/settings.py`)

Pydantic settings loaded from environment variables:

**Required:**
- `POLYGON_PRIVATE_KEY` - Polygon wallet private key
- `DEEPSEEK_API_KEY` - DeepSeek API key
- `NEWS_API_KEY` - NewsAPI key

**Trading Parameters:**
- `max_position_pct` - Max 20% per position
- `max_exposure_pct` - Max 70% total exposure
- `min_confidence` - 70% AI confidence threshold
- `kelly_fraction` - Kelly criterion multiplier

**Risk Management:**
- `drawdown_pause_pct` - 40% drawdown triggers pause
- `max_daily_trades` - 20 trades per day
- `max_trades_per_market` - 3 per market

**Arbitrage:**
- `arb_min_spread` - 0.5 cent minimum spread
- `arb_max_position` - $100 per arbitrage trade

## Risk Management

### Position Sizing
Kelly criterion with configurable fraction:

```python
def kelly_from_market_price(estimated_prob, market_price, fraction=1.0):
    odds = 1.0 / market_price
    f = (estimated_prob * odds - (1 - estimated_prob)) / odds
    return min(f * fraction, 1.0)
```

### Drawdown Protection
- Track peak balance
- Calculate current drawdown
- Pause trading at 40% threshold
- Resume requires manual intervention

### Atomic Execution
Arbitrage uses atomic execution with rollback:
1. Submit YES order
2. Submit NO order
3. If either fails, cancel/sell the other
4. Track failed rollbacks for monitoring

## Notifications

### Telegram Bot Manager (`src/bot/utils/telegram_manager.py`)

Full bot control via Telegram:
- `/status` - Comprehensive status
- `/pause` / `/resume` - Trading control
- `/stop` - Terminate process
- `/strategies` - Strategy management
- `/pnl` - P&L report
- Interactive inline keyboards

### Trade Alerts (`src/bot/utils/notifications.py`)

Multi-provider notification system:
- `TelegramNotifier` - Telegram alerts
- `ConsoleNotifier` - Log output
- `NotificationManager` - Aggregates all providers

## Persistence

### Redis Cache (`src/bot/utils/redis_cache.py`)
- Position state persistence
- Trade history storage
- Statistics tracking
- Cross-restart recovery

### Portfolio Tracking (`src/bot/utils/portfolio.py`)
- Trade recording
- P&L calculation
- Sharpe ratio
- Max drawdown tracking

## Testing

101 tests covering:
- Core trading logic
- Arbitrage execution
- News fetching and parsing
- AI decision parsing
- Strategy execution
- Portfolio tracking

Run tests:
```bash
pytest tests/ -v
```

## Deployment

### Quick Start
```bash
pip install -e .
cp .env.example .env
# Edit .env with API keys
python -m bot.main --simulate
```

### Live Trading
```bash
python -m bot.main --live
# Requires confirmation prompt
```

### CLI Options
```bash
--simulate          # Simulation mode (default)
--live              # Live trading
--arb               # Arbitrage only
--all               # All strategies
--bankroll AMOUNT   # Override bankroll
--log-level LEVEL   # DEBUG/INFO/WARNING/ERROR
```
