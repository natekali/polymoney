# Polymarket Trading Bot - Setup Guide

Complete guide for deploying this bot on a new device.

## Quick Start (5 minutes)

```bash
# 1. Clone/Copy the project
git clone <your-repo> polymoney
cd polymoney

# 2. Create virtual environment
python -m venv venv
source venv/bin/activate  # Linux/Mac
# OR
venv\Scripts\activate  # Windows

# 3. Install dependencies
pip install -e .

# 4. Configure environment
cp .env.example .env
# Edit .env with your API keys (see below)

# 5. Test in simulation mode
python -m bot.main --simulate

# 6. Run live (when ready)
python -m bot.main --live --all
```

## Prerequisites

### System Requirements
- Python 3.11 or higher
- 2GB RAM minimum
- Stable internet connection
- VPN (recommended - bot auto-detects)

### Required Accounts

| Service | Purpose | Get From |
|---------|---------|----------|
| Polymarket | Trading | https://polymarket.com |
| NewsAPI | News source 1 | https://newsapi.org/register |
| GNews | News source 2 | https://gnews.io/ |
| NewsData | News source 3 | https://newsdata.io/ |
| DeepSeek | AI analysis | https://platform.deepseek.com/ |
| Redis Labs | Caching | https://redis.com/try-free/ |
| Telegram | Control | @BotFather |

## Step-by-Step Setup

### Step 1: Install Python

**Windows:**
```powershell
# Download from python.org or use winget:
winget install Python.Python.3.11
```

**Linux:**
```bash
sudo apt update
sudo apt install python3.11 python3.11-venv python3-pip
```

**Mac:**
```bash
brew install python@3.11
```

### Step 2: Get the Bot

**Option A: Copy from existing device**
```bash
# Create a zip of the project (excluding .env, venv, __pycache__)
# Transfer to new device and extract
```

**Option B: Use Git**
```bash
git clone <your-repository-url> polymoney
cd polymoney
```

### Step 3: Setup Virtual Environment

```bash
# Create virtual environment
python -m venv venv

# Activate it
# Windows:
venv\Scripts\activate
# Linux/Mac:
source venv/bin/activate

# Install dependencies
pip install -e .
```

### Step 4: Configure Environment

```bash
# Copy example config
cp .env.example .env

# Edit with your credentials
notepad .env  # Windows
nano .env     # Linux
```

### Step 5: Get API Keys

#### Polymarket Credentials

1. Go to https://polymarket.com and log in
2. Open browser Developer Tools (F12)
3. Go to Application → Local Storage → polymarket.com
4. Find and copy:
   - `POLYGON_PRIVATE_KEY` - Your wallet private key
   - `POLYMARKET_API_KEY` - API key
   - `POLYMARKET_API_SECRET` - API secret
   - `POLYMARKET_FUNDER_ADDRESS` - Your proxy wallet address

#### News API Keys

**NewsAPI.org:**
1. Go to https://newsapi.org/register
2. Create free account
3. Copy API key

**GNews.io:**
1. Go to https://gnews.io/
2. Sign up for free
3. Get API key from dashboard

**NewsData.io:**
1. Go to https://newsdata.io/
2. Create free account
3. Copy API key

#### DeepSeek API

1. Go to https://platform.deepseek.com/
2. Create account
3. Add credits ($5 minimum)
4. Generate API key

#### Redis (Caching)

**Option A: Local Redis**
```bash
# Windows (WSL or Docker)
docker run -d -p 6379:6379 redis

# Linux
sudo apt install redis-server
sudo systemctl start redis
```
Use: `REDIS_URL=redis://localhost:6379/0`

**Option B: Redis Labs (Cloud - Free)**
1. Go to https://redis.com/try-free/
2. Create free database
3. Copy connection URL

#### Telegram Bot

1. Message @BotFather on Telegram
2. Send `/newbot`
3. Follow prompts, copy token
4. Message @userinfobot to get your chat ID

### Step 6: Test the Bot

```bash
# Run all tests
python -m pytest tests/ -v

# Test simulation mode
python -m bot.main --simulate

# Watch for 5 minutes to ensure no errors
```

### Step 7: Go Live

```bash
# Start with all strategies
python -m bot.main --live --all

# Or arbitrage only (safest)
python -m bot.main --live --arb
```

## Running as a Service

### Windows (Task Scheduler)

1. Create `run_bot.bat`:
```batch
@echo off
cd C:\path\to\polymoney
call venv\Scripts\activate
python -m bot.main --live --all
```

2. Open Task Scheduler
3. Create Basic Task → Run at startup

### Linux (systemd)

Create `/etc/systemd/system/polymoney.service`:
```ini
[Unit]
Description=Polymarket Trading Bot
After=network.target

[Service]
Type=simple
User=your_user
WorkingDirectory=/path/to/polymoney
Environment=PATH=/path/to/polymoney/venv/bin
ExecStart=/path/to/polymoney/venv/bin/python -m bot.main --live --all
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Enable and start:
```bash
sudo systemctl enable polymoney
sudo systemctl start polymoney
sudo systemctl status polymoney
```

### Docker (Optional)

Create `Dockerfile`:
```dockerfile
FROM python:3.11-slim
WORKDIR /app
COPY . .
RUN pip install -e .
CMD ["python", "-m", "bot.main", "--live", "--all"]
```

Run:
```bash
docker build -t polymoney .
docker run -d --env-file .env --name polymoney-bot polymoney
```

## Telegram Commands

Once running, control the bot via Telegram:

| Command | Description |
|---------|-------------|
| `/status` | Show current status |
| `/stats` | Show detailed statistics |
| `/pause` | Pause trading |
| `/resume` | Resume trading |
| `/stop` | Stop the bot |

## Troubleshooting

### "Balance shows $0"
- Check `CLOB_SIGNATURE_TYPE=1` for embedded wallets
- Verify `POLYMARKET_FUNDER_ADDRESS` is correct

### "Rate limited on all news sources"
- Bot auto-rotates between sources
- Wait 1 hour for cooldowns to reset
- Add more API keys (GNews, NewsData)

### "No trades executing"
- Check if markets have opportunities
- Verify balance is sufficient
- Check Telegram for errors

### "Connection errors"
- Check internet/VPN
- Verify Redis URL is correct
- Check API keys are valid

## Security Notes

1. **Never share your .env file** - Contains private keys
2. **Use a VPN** - Polymarket may be region-restricted
3. **Start with simulation** - Test before live trading
4. **Small positions** - Start conservative

## File Structure

```
polymoney/
├── .env                 # Your configuration (DO NOT SHARE)
├── .env.example         # Template configuration
├── src/bot/
│   ├── main.py          # Entry point
│   ├── config/          # Settings
│   ├── core/            # Trading logic
│   ├── strategies/      # Trading strategies
│   └── utils/           # Helpers
├── tests/               # Test suite
└── SETUP.md             # This file
```

## Support

- Check logs: `tail -f polymoney.log`
- Run tests: `python -m pytest tests/ -v`
- Telegram: Monitor via bot commands
