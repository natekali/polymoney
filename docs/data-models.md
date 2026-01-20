# Polymoney Data Models Reference

## Core Data Models

### NewsItem (`src/bot/core/news_fetcher.py`)

```python
@dataclass
class NewsItem:
    title: str           # News headline
    description: str     # Full description/summary
    url: str            # Source URL
    published_at: datetime  # Publication timestamp
    source: str         # News source name
    keywords: list[str]  # Extracted keywords for matching
```

### Market (`src/bot/core/market_matcher.py`)

```python
@dataclass
class Market:
    id: str                          # Market UUID
    condition_id: str                # Condition UUID
    question: str                    # Market question
    description: str                 # Full description
    outcomes: list[str]              # ["Yes", "No"]
    outcome_tokens: list[str]        # CLOB token IDs
    liquidity_usd: float            # Current liquidity
    volume_usd: float               # Trading volume
    end_date_iso: str               # Resolution date ISO
    current_prices: dict[str, float]  # {"Yes": 0.55, "No": 0.45}
    active: bool                     # Is market active
    category: str                    # Market category
    tags: list[str]                 # Associated tags
    resolved_outcome: str | None     # Winning outcome after resolution

    # Methods
    def is_expired() -> bool
    def time_until_end_hours() -> float
    def edge_potential(sentiment: float) -> float
```

### TradingDecision (`src/bot/core/ai_decider.py`)

```python
@dataclass
class TradingDecision:
    decision: str      # "yes", "no", or "pass"
    confidence: float  # 0.0 to 1.0
    reason: str        # Chain-of-thought explanation
```

### Position (`src/bot/core/trader.py`)

```python
@dataclass
class Position:
    market_id: str       # Market UUID
    outcome: str         # "Yes" or "No"
    token_id: str        # CLOB token ID
    avg_price: float     # Average entry price
    shares: float        # Number of shares held
    size_usd: float      # Position value in USD
    entry_time: datetime # When position opened
    take_profit: float   # Take profit price (default 0.95)
    stop_loss: float     # Stop loss price (default 0.0)
```

### TradeResult (`src/bot/core/trader.py`)

```python
@dataclass
class TradeResult:
    success: bool         # Trade executed successfully
    order_id: str | None  # CLOB order ID
    filled_size: float    # Size filled in USD
    avg_fill_price: float # Average fill price
    error: str | None     # Error message if failed
    simulated: bool       # True if simulation mode
```

## Arbitrage Models

### ArbitrageOpportunity (`src/bot/core/arbitrage.py`)

```python
@dataclass
class ArbitrageOpportunity:
    market_id: str        # Market UUID
    condition_id: str     # Condition UUID
    question: str         # Market question
    yes_price: float      # Current YES price
    no_price: float       # Current NO price
    combined_price: float # YES + NO price
    spread: float         # 1.0 - combined_price
    profit_cents: float   # Expected profit per share in cents
    liquidity_usd: float  # Available liquidity
    yes_token_id: str     # YES token ID
    no_token_id: str      # NO token ID
    end_time: datetime    # Market resolution time
```

### ArbitragePosition (`src/bot/core/arbitrage.py`)

```python
@dataclass
class ArbitragePosition:
    id: str                    # Position UUID
    market_id: str             # Market UUID
    question: str              # Market question
    yes_order_id: str          # YES order ID
    no_order_id: str           # NO order ID
    yes_shares: float          # YES shares bought
    no_shares: float           # NO shares bought
    total_cost: float          # Total position cost
    expected_profit: float     # Expected profit at resolution
    entry_time: datetime       # When position opened
    status: str               # "open", "resolved", "failed"
    actual_pnl: float         # Actual P&L after resolution
```

### ArbitrageResult (`src/bot/core/arbitrage.py`)

```python
@dataclass
class ArbitrageResult:
    success: bool                    # Execution successful
    position: ArbitragePosition | None  # Position if successful
    error: str | None               # Error message if failed
    execution_state: ExecutionState  # Current execution state
    yes_filled: bool                # YES order filled
    no_filled: bool                 # NO order filled
```

### ExecutionState (Enum)

```python
class ExecutionState(str, Enum):
    PENDING = "pending"
    YES_SUBMITTED = "yes_submitted"
    YES_FILLED = "yes_filled"
    NO_SUBMITTED = "no_submitted"
    NO_FILLED = "no_filled"
    COMPLETE = "complete"
    PARTIAL_FILL = "partial_fill"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"
```

## Strategy Models

### StrategyConfig (`src/bot/strategies/base.py`)

```python
@dataclass
class StrategyConfig:
    enabled: bool = True
    max_position_usd: float = 100.0
    min_profit_pct: float = 0.01
    max_daily_trades: int = 100
    scan_interval_ms: int = 2000
    risk_limit_pct: float = 0.1  # Max % of bankroll
    params: dict[str, Any] = field(default_factory=dict)
```

### StrategyResult (`src/bot/strategies/base.py`)

```python
@dataclass
class StrategyResult:
    success: bool
    strategy_name: str
    action: str           # "buy", "sell", "hold", "arbitrage"
    market_id: str = ""
    outcome: str = ""     # "Yes", "No", "Both"
    size_usd: float = 0.0
    price: float = 0.0
    expected_profit: float = 0.0
    actual_profit: float = 0.0
    execution_time_ms: float = 0.0
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime
```

### StrategyStats (`src/bot/strategies/base.py`)

```python
@dataclass
class StrategyStats:
    name: str
    state: StrategyState
    trades_today: int = 0
    trades_total: int = 0
    wins: int = 0
    losses: int = 0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    exposure_usd: float = 0.0
    best_trade: float = 0.0
    worst_trade: float = 0.0
    avg_trade: float = 0.0
    win_rate: float = 0.0
    last_trade_time: datetime | None
    last_scan_time: datetime | None
    error_count: int = 0
    last_error: str = ""
```

### StrategyState (Enum)

```python
class StrategyState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    PAUSED = "paused"
    ERROR = "error"
```

### StrategyAllocation (`src/bot/strategies/manager.py`)

```python
@dataclass
class StrategyAllocation:
    strategy_name: str
    enabled: bool = True
    max_exposure_pct: float = 0.1  # Max 10% of bankroll
    priority: int = 1              # Higher = more priority
    scan_interval_ms: int = 5000
```

### ManagerStats (`src/bot/strategies/manager.py`)

```python
@dataclass
class ManagerStats:
    total_strategies: int = 0
    active_strategies: int = 0
    total_trades: int = 0
    total_pnl: float = 0.0
    total_exposure: float = 0.0
    best_strategy: str = ""
    worst_strategy: str = ""
    last_trade_time: datetime | None = None
```

## Portfolio Models

### Trade (`src/bot/utils/portfolio.py`)

```python
@dataclass
class Trade:
    id: str
    market_id: str
    market_question: str
    outcome: str          # "Yes" or "No"
    side: str            # "buy" or "sell"
    size_usd: float
    price: float
    shares: float
    timestamp: datetime
    simulated: bool = True
    pnl: float | None = None      # Set when closed
    closed_at: datetime | None = None
```

### PortfolioStats (`src/bot/utils/portfolio.py`)

```python
@dataclass
class PortfolioStats:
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
```

## Capital Management Models

### CapitalState (`src/bot/core/capital_manager.py`)

```python
@dataclass
class CapitalState:
    balance_usdc: float = 0.0
    available_balance: float = 0.0  # Balance minus open positions
    total_exposure: float = 0.0
    unrealized_pnl: float = 0.0
    realized_pnl: float = 0.0
    peak_balance: float = 0.0
    current_drawdown: float = 0.0
    last_updated: datetime
```

### StrategyPerformance (`src/bot/core/capital_manager.py`)

```python
@dataclass
class StrategyPerformance:
    name: str
    total_trades: int = 0
    winning_trades: int = 0
    total_pnl: float = 0.0
    avg_profit_per_trade: float = 0.0
    win_rate: float = 0.0
    last_trade_time: datetime | None = None
    enabled: bool = True
    allocation_pct: float = 0.0
```

## Notification Models

### TradeAlert (`src/bot/utils/notifications.py`)

```python
@dataclass
class TradeAlert:
    market_question: str
    outcome: str
    size_usd: float
    price: float
    confidence: float
    reason: str
    timestamp: datetime
    simulated: bool = True
```

## Telegram Models

### BotState (Enum) (`src/bot/utils/telegram_manager.py`)

```python
class BotState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPING = "stopping"
    ERROR = "error"
```

### BotInfo (`src/bot/utils/telegram_manager.py`)

```python
@dataclass
class BotInfo:
    state: BotState
    mode: str          # "SIMULATION" or "LIVE"
    strategy: str      # Active strategy name
    uptime_seconds: float
    start_time: datetime | None

    # Statistics
    actions: ActionStats

    # API usage
    apis: dict[str, APIStats]

    # Portfolio
    bankroll: float
    exposure_pct: float
    realized_pnl: float
    unrealized_pnl: float
    open_positions: int
    daily_pnl: float

    # Error tracking
    last_error: str
    error_count: int
    critical_errors: list[str]
    error_timestamps: list[datetime]
    total_errors_all_time: int

    # Standby status
    standby_apis: dict[str, int]  # api_name -> remaining_seconds
```

### APIStats (`src/bot/utils/telegram_manager.py`)

```python
@dataclass
class APIStats:
    name: str
    requests: int = 0
    errors: int = 0
    rate_limits: int = 0
    last_error: str = ""
    last_used: datetime | None = None
    avg_latency_ms: float = 0.0
    is_healthy: bool = True
```

### ActionStats (`src/bot/utils/telegram_manager.py`)

```python
@dataclass
class ActionStats:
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
```
