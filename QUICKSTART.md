# Polymarket Trading Bot - Quick Start

## Prerequisites

- Python 3.11+
- USDC on Polygon network in your wallet
- API keys configured in `.env`

## Installation

```bash
cd C:\Users\guyka\OneDrive\Desktop\polymoney

# Install dependencies
pip install -e .
# OR with poetry
poetry install
```

## Configuration

**Create `.env` file in the project root:**

```bash
# Copy the example and edit with your keys
copy .env.example .env
notepad .env
```

The `.env` file must be at: `C:\Users\guyka\OneDrive\Desktop\polymoney\.env`

## Running the Bot

### Option 1: From the `src` folder (Recommended)

```bash
cd C:\Users\guyka\OneDrive\Desktop\polymoney\src

# Simulation mode (no real money)
python -m bot.main --simulate

# Live trading (real money)
python -m bot.main --live

# Arbitrage strategy only
python -m bot.main --live --arb
```

### Option 2: With PYTHONPATH (from project root)

```bash
cd C:\Users\guyka\OneDrive\Desktop\polymoney

# Windows CMD
set PYTHONPATH=src && python -m bot.main --simulate

# Windows PowerShell
$env:PYTHONPATH="src"; python -m bot.main --simulate

# Linux/Mac
PYTHONPATH=src python -m bot.main --simulate
```

## Strategies

| Mode | Description |
|------|-------------|
| `--simulate` | Paper trading, no real transactions |
| `--live` | News + Arbitrage strategies combined |
| `--live --arb` | Only 15-min window arbitrage |

## What Each Strategy Does

**News Trading**: Monitors news, matches to markets, AI analyzes for edge, executes trades.

**Arbitrage**: Scans 15-min window markets (BTC, SOL, XRP) for YES+NO < $1.00, buys both sides, locks profit when market resolves.

## Required .env Keys

```
POLYGON_PRIVATE_KEY=0x...    # Your wallet
DEEPSEEK_API_KEY=...         # AI decisions
NEWS_API_KEY=...             # News feed
```

## Optional (Recommended)

```
TELEGRAM_BOT_TOKEN=...       # Trade alerts
TELEGRAM_CHAT_ID=...
REDIS_URL=redis://...        # Caching
```

## Monitoring

Logs output to console. With Telegram configured, you'll receive:
- Trade execution alerts
- Daily P&L summaries
- Error notifications

## Safety

- Bot confirms before live trading
- 40% drawdown auto-pause
- Max 70% exposure limit
- Atomic execution with rollback

## Stop the Bot

Press `Ctrl+C` - graceful shutdown closes positions cleanly.
