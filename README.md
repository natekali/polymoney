# Polymoney

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Tests](https://img.shields.io/badge/tests-101%20passing-brightgreen.svg)]()  

<img width="1408" height="683" alt="Gemini_Generated_Image_xvyezwxvyezwxvye" src="https://github.com/user-attachments/assets/e937a007-5ee3-4f5c-abfa-84d4b668401b" />  

**Automated trading bot for [Polymarket](https://polymarket.com) prediction markets** using AI-powered news analysis and arbitrage strategies.

## Overview

Polymoney is a dual-strategy trading bot that:

1. **News-Based Alpha** - Fetches breaking news from 7 sources, matches to relevant markets using semantic similarity, and uses DeepSeek AI to analyze impact and make trading decisions
2. **Arbitrage** - Scans for pricing inefficiencies where YES + NO < $1.00, locking in guaranteed profit

## Features

- Multi-source news fetching (7 APIs with automatic rotation)
- Semantic market matching using sentence-transformers
- AI trading decisions with chain-of-thought reasoning (DeepSeek)
- Kelly criterion position sizing
- Comprehensive risk management (drawdown limits, position caps)
- Telegram bot for monitoring and control
- Simulation mode for safe testing

---

## Quick Start

### Prerequisites

- Python 3.11+
- Polymarket account with USDC balance
- API keys (see [Configuration](#configuration))

### Installation

```bash
# Clone the repository
git clone https://github.com/natekali/polymoney.git
cd polymoney

# Create and activate virtual environment
python -m venv venv
# Windows:
venv\Scripts\activate
# Linux/Mac:
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
pip install -e .
```

### Configuration

1. Copy the example environment file:
```bash
cp .env.example .env
```

2. Edit `.env` with your credentials (see [Configuration Guide](#configuration-guide) below)

### Run the Bot

```bash
# Simulation mode (recommended first)
python -m bot.main --simulate

# Arbitrage only
python -m bot.main --simulate --arb

# All strategies
python -m bot.main --simulate --all

# Live trading (requires confirmation)
python -m bot.main --live
```

---

## Configuration Guide

### Required API Keys

| Variable | Description | Get it from |
|----------|-------------|-------------|
| `POLYGON_PRIVATE_KEY` | Polygon wallet private key (0x...) | Export from your wallet |
| `DEEPSEEK_API_KEY` | DeepSeek AI API key | [platform.deepseek.com](https://platform.deepseek.com/) |
| `NEWS_API_KEY` | NewsAPI.org key (100 req/day free) | [newsapi.org](https://newsapi.org/register) |

### Embedded Wallet Setup (Google/Email Login)

If you log into Polymarket with Google or email (not MetaMask), you need these additional settings:

```env
# Your Polymarket proxy contract address
POLYMARKET_FUNDER_ADDRESS=0x_your_proxy_address_here

# Signature type: 0=EOA wallet, 1=Email/Magic/Privy, 2=Browser proxy
CLOB_SIGNATURE_TYPE=1
```

**Finding your Funder Address:**
1. Log into Polymarket in your browser
2. Open DevTools (F12) > Network tab
3. Look for your address in API calls, or check your profile page

### Optional API Keys (Better News Coverage)

| Variable | Description | Get it from |
|----------|-------------|-------------|
| `GNEWS_API_KEY` | GNews.io (100 req/day) | [gnews.io](https://gnews.io/) |
| `NEWSDATA_API_KEY` | NewsData.io (200 credits/day) | [newsdata.io](https://newsdata.io/) |
| `CURRENTS_API_KEY` | Currents API (600 req/day) | [currentsapi.services](https://currentsapi.services/) |
| `THENEWSAPI_KEY` | TheNewsAPI (100 req/day) | [thenewsapi.com](https://www.thenewsapi.com/) |
| `MEDIASTACK_API_KEY` | MediaStack (500 req/month) | [mediastack.com](https://mediastack.com/) |
| `WORLDNEWSAPI_KEY` | WorldNewsAPI (100 req/day) | [worldnewsapi.com](https://worldnewsapi.com/) |

### Telegram Setup (Recommended)

Control and monitor your bot via Telegram:

1. Create a bot with [@BotFather](https://t.me/botfather) and get the token
2. Get your chat ID from [@userinfobot](https://t.me/userinfobot)
3. Add to `.env`:
```env
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id
```

### Trading Settings

| Variable | Default | Description |
|----------|---------|-------------|
| `SIMULATE` | `true` | Simulation mode (no real trades) |
| `INITIAL_BANKROLL` | `1000` | Starting balance for simulation |
| `MAX_POSITION_PCT` | `0.20` | Max 20% of bankroll per position |
| `MAX_EXPOSURE_PCT` | `0.70` | Max 70% total exposure |
| `MIN_CONFIDENCE` | `0.70` | Min AI confidence to trade |
| `DRAWDOWN_PAUSE_PCT` | `0.40` | Pause at 40% drawdown |
| `MAX_DAILY_TRADES` | `20` | Daily trade limit |

---

## Strategies

### News-Based Alpha (Primary)

1. **Fetch** breaking news from 7 APIs in parallel
2. **Extract** market-relevant keywords (crypto, politics, etc.)
3. **Match** news to Polymarket markets using semantic similarity
4. **Analyze** with DeepSeek AI for trading decisions
5. **Execute** trades only when edge > 5% and confidence > 70%
6. **Size** positions using Kelly criterion

### Arbitrage

Scans for risk-free profit opportunities:
- Finds markets where YES + NO prices sum to < $1.00
- Buys equal amounts on both sides
- Profit locked in regardless of outcome

### Additional Strategies

| Strategy | Description |
|----------|-------------|
| **Spread Farming** | Capture bid-ask spreads through rapid trading |
| **Market Making** | Provide liquidity with two-sided quotes |
| **Resolution Farming** | Buy near-certain outcomes (95%+ probability) |
| **Whale Copy** | Mirror high win-rate traders |
| **Dip Buying** | Buy significant price drops (15%+) |

---

## Telegram Commands

| Command | Description |
|---------|-------------|
| `/status` | Current portfolio and bot status |
| `/pnl` | Today's P&L summary |
| `/positions` | View open positions |
| `/pause` | Pause trading |
| `/resume` | Resume trading |
| `/strategies` | Manage individual strategies |
| `/health` | System health check |
| `/menu` | Interactive control panel |

---

## CLI Reference

```bash
python -m bot.main --help
```

| Option | Description |
|--------|-------------|
| `--simulate, -s` | Simulation mode (default) |
| `--live, -l` | Live trading (requires confirmation) |
| `--arb` | Arbitrage strategy only |
| `--news` | News-based strategy only |
| `--all` | All strategies enabled |
| `--log-level` | DEBUG, INFO, WARNING, ERROR |

---

## Project Structure

```
polymoney/
├── src/bot/
│   ├── main.py              # Entry point & orchestrator
│   ├── config/
│   │   └── settings.py      # Pydantic settings from .env
│   ├── core/
│   │   ├── ai_decider.py    # DeepSeek AI decisions
│   │   ├── arbitrage.py     # Arbitrage scanner & executor
│   │   ├── market_matcher.py # Semantic market matching
│   │   ├── news_fetcher.py  # Multi-source news fetching
│   │   ├── trader.py        # CLOB order execution
│   │   └── ...
│   ├── strategies/
│   │   ├── spread_farming.py
│   │   ├── market_making.py
│   │   ├── resolution_farming.py
│   │   └── ...
│   └── utils/
│       ├── embeddings.py    # Sentence transformers
│       ├── kelly.py         # Kelly criterion sizing
│       └── telegram_manager.py
├── tests/                   # 101 tests
├── .env.example             # Configuration template
├── requirements.txt
└── pyproject.toml
```

---

## Testing

```bash
# Run all tests
pytest tests/ -v

# With coverage
pytest tests/ -v --cov=src/bot

# Specific test file
pytest tests/test_arbitrage.py -v
```

---

## Troubleshooting

### "Balance too low"
Fund your Polymarket account. Minimum $10 required.

### "All news sources rate limited"
Free tiers have daily limits. The bot rotates automatically. For production, consider paid API plans.

### Connection errors
Use a VPN if Polymarket is restricted in your region.

### Embedded wallet issues
Verify `CLOB_SIGNATURE_TYPE` matches your login method and `POLYMARKET_FUNDER_ADDRESS` is correct.

---

## Risk Warning

**USE AT YOUR OWN RISK**

- Live mode trades real money
- Prediction markets carry significant financial risk
- Past performance does not guarantee future results
- Always test in simulation mode first
- Never trade more than you can afford to lose
- Ensure compliance with local laws

---

## License

[MIT License](LICENSE)

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

## Acknowledgments

- [Polymarket](https://polymarket.com) - Prediction market platform
- [DeepSeek](https://deepseek.com) - AI analysis
- [py-clob-client](https://github.com/Polymarket/py-clob-client) - Polymarket API client
