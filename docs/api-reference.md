# Polymoney API Reference

## External APIs

### 1. Polymarket CLOB API

**Base URL:** `https://clob.polymarket.com`

**Client:** `py-clob-client` (Python SDK)

**Authentication:** Polygon wallet private key + API credentials

**Key Operations:**

```python
# Initialize client
from py_clob_client.client import ClobClient

client = ClobClient(
    host="https://clob.polymarket.com",
    key=private_key,
    chain_id=137,  # Polygon mainnet
)
client.set_api_creds(client.derive_api_key())

# Create order
order = client.create_order(OrderArgs(
    token_id=token_id,
    price=price,
    size=size,
    side=side,  # BUY or SELL
    order_type=OrderType.GTD,  # Good-till-date
    expiration=expiration_timestamp,
))

# Get balance
from py_clob_client.clob_types import BalanceAllowanceParams, AssetType
params = BalanceAllowanceParams(asset_type=AssetType.COLLATERAL)
balance = client.get_balance_allowance(params)

# Cancel order
client.cancel(order_id)
```

**Used in:**
- `src/bot/core/trader.py` - Trade execution
- `src/bot/core/arbitrage.py` - Arbitrage execution
- `src/bot/core/capital_manager.py` - Balance fetching

### 2. Gamma Markets API

**Base URL:** `https://gamma-api.polymarket.com`

**Authentication:** None (public API)

**Endpoints:**

```
GET /markets
    ?active=true
    ?closed=false
    ?limit=500

Response:
[{
    "id": "market-uuid",
    "conditionId": "condition-uuid",
    "question": "Will X happen?",
    "description": "Full description...",
    "outcomes": "Yes,No",
    "outcomePrices": "[0.55, 0.45]",
    "clobTokenIds": "[token1, token2]",
    "liquidity": 50000,
    "volume": 100000,
    "endDate": "2024-12-31T00:00:00Z",
    "active": true,
    "category": "politics"
}]

GET /markets/{id}
    Returns single market details
```

**Used in:**
- `src/bot/core/market_matcher.py` - Market data fetching
- `src/bot/core/arbitrage.py` - Market scanning

### 3. DeepSeek AI API

**Base URL:** `https://api.deepseek.com/v1`

**Client:** OpenAI-compatible SDK

**Authentication:** API key via `Authorization: Bearer <key>`

**Usage:**

```python
from openai import OpenAI

client = OpenAI(
    api_key=deepseek_api_key,
    base_url="https://api.deepseek.com/v1"
)

response = client.chat.completions.create(
    model="deepseek-chat",
    messages=[
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt}
    ],
    temperature=0.3,
    max_tokens=500,
)
```

**Used in:**
- `src/bot/core/ai_decider.py` - Trading decisions

### 4. News APIs

#### NewsAPI

**Base URL:** `https://newsapi.org/v2`

```
GET /everything
    ?apiKey=<key>
    ?q=<query>
    ?from=<date>
    ?sortBy=publishedAt
    ?language=en
```

#### GNews

**Base URL:** `https://gnews.io/api/v4`

```
GET /search
    ?apikey=<key>
    ?q=<query>
    ?from=<date>
    ?lang=en
```

#### NewsData.io

**Base URL:** `https://newsdata.io/api/1`

```
GET /news
    ?apikey=<key>
    ?q=<query>
    ?language=en
```

#### Currents API

**Base URL:** `https://api.currentsapi.services/v1`

```
GET /search
    ?apiKey=<key>
    ?keywords=<query>
    ?language=en
```

#### TheNewsAPI

**Base URL:** `https://api.thenewsapi.com/v1`

```
GET /news/all
    ?api_token=<key>
    ?search=<query>
    ?language=en
```

#### MediaStack

**Base URL:** `https://api.mediastack.com/v1`

```
GET /news
    ?access_key=<key>
    ?keywords=<query>
    ?languages=en
```

#### WorldNewsAPI

**Base URL:** `https://api.worldnewsapi.com`

```
GET /search-news
    ?api-key=<key>
    ?text=<query>
    ?language=en
```

**Used in:**
- `src/bot/core/news_fetcher.py` - News aggregation

### 5. Telegram Bot API

**Base URL:** `https://api.telegram.org/bot<token>`

**Key Endpoints:**

```
GET /getUpdates
    ?timeout=30
    ?offset=<last_update_id>

POST /sendMessage
    {
        "chat_id": "<chat_id>",
        "text": "<message>",
        "parse_mode": "HTML",
        "reply_markup": {...}
    }

POST /answerCallbackQuery
    {"callback_query_id": "<id>"}
```

**Used in:**
- `src/bot/utils/telegram_manager.py` - Bot control
- `src/bot/utils/notifications.py` - Alerts

## Internal APIs

### NewsFetcher

```python
class NewsFetcher:
    async def connect() -> None
    async def disconnect() -> None
    async def fetch_latest() -> list[NewsItem]
    def get_standby_remaining(source: str) -> int
```

### MarketMatcher

```python
class MarketMatcher:
    async def connect() -> None
    async def disconnect() -> None
    async def find_markets(news: NewsItem) -> list[Market]
    async def get_market_by_id(market_id: str) -> Market | None
    async def get_hot_markets(min_volume: float) -> list[Market]
```

### AIDecider

```python
class AIDecider:
    async def analyze(
        news: NewsItem,
        market: Market
    ) -> TradingDecision
```

### Trader

```python
class Trader:
    async def connect() -> None
    async def disconnect() -> None
    async def execute(
        market: Market,
        decision: TradingDecision
    ) -> TradeResult
    def get_position(market_id: str) -> Position | None
    def get_all_positions() -> dict[str, Position]
    async def check_position_prices(matcher: MarketMatcher) -> dict
    async def execute_position_exit(
        market_id: str,
        position: Position,
        current_price: float,
        reason: str
    ) -> dict
```

### ArbitrageScanner

```python
class ArbitrageScanner:
    async def connect() -> None
    async def disconnect() -> None
    async def scan_once() -> list[ArbitrageOpportunity]
```

### ArbitrageExecutor

```python
class ArbitrageExecutor:
    async def connect() -> None
    async def disconnect() -> None
    async def execute(
        opportunity: ArbitrageOpportunity
    ) -> ArbitrageResult
    async def check_resolutions() -> list[ArbitragePosition]
    def get_stats() -> dict
```

### CapitalManager

```python
class CapitalManager:
    async def connect() -> None
    async def disconnect() -> None
    async def refresh_balance() -> float
    def get_available_capital() -> float
    def calculate_position_size(
        strategy_name: str,
        confidence: float,
        risk_factor: float
    ) -> float
    def sync_realized_profit(pnl: float, source: str) -> None
    def check_and_compound(capital_scaler: Any) -> dict
```

### StrategyManager

```python
class StrategyManager:
    def register_strategy(
        strategy: BaseStrategy,
        allocation: StrategyAllocation
    ) -> None
    async def start_all() -> None
    async def stop_all() -> None
    async def start_strategy(name: str) -> bool
    async def stop_strategy(name: str) -> bool
    def pause_all() -> int
    def resume_all() -> int
    def get_stats() -> ManagerStats
    async def get_results(timeout: float) -> list[StrategyResult]
    async def rebalance_strategies() -> dict
```

### TelegramBotManager

```python
class TelegramBotManager:
    async def connect() -> None
    async def disconnect() -> None
    async def start_polling() -> None
    async def stop() -> None
    async def send_message(text: str, ...) -> bool
    async def send_trade_alert(...) -> None
    def track_api_call(api_name: str, success: bool) -> None
    def track_action(action: str, details: dict) -> None
    def update_portfolio_stats(...) -> None
    def record_error(error: str, critical: bool) -> None
```

## Error Handling

### Retry Logic

All external API calls use `tenacity` for retries:

```python
from tenacity import retry, stop_after_attempt, wait_exponential

@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    reraise=True,
)
async def api_call():
    ...
```

### Rate Limiting

News APIs implement source rotation:
1. Try primary source
2. On 429 error, mark source as rate-limited
3. Put in 24-hour standby
4. Rotate to next available source
5. Track available sources count

### Atomic Operations

Arbitrage uses atomic execution:
1. Execute first order
2. On success, execute second order
3. On second failure, rollback first order
4. Track failed rollbacks for monitoring
