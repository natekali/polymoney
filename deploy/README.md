# Polymoney Bot - Deployment Guide

Deploy the trading bot to a remote Ubuntu server for 24/7 operation.

## Quick Start (Recommended)

### Option 1: PowerShell (Windows)

```powershell
cd C:\Users\guyka\OneDrive\Desktop\polymoney\deploy
.\deploy.ps1 -HostIP "YOUR_NUK_IP_ADDRESS"
```

You'll be prompted for the SSH password (`natekali`).

### Option 2: Manual Transfer + Server Script

1. **Transfer files via SCP:**
```bash
scp -r /c/Users/guyka/OneDrive/Desktop/polymoney nate@YOUR_NUK_IP:/home/nate/apps/
```

2. **SSH into the server:**
```bash
ssh nate@YOUR_NUK_IP
```

3. **Run the setup script:**
```bash
cd ~/apps/polymoney/deploy
chmod +x server_setup.sh
./server_setup.sh
```

---

## Post-Deployment Steps

After running the deployment script, SSH into the server and complete these steps:

### 1. Configure ProtonVPN

```bash
# Login to ProtonVPN (interactive)
protonvpn-cli login

# Connect to Netherlands (required for Polymarket)
protonvpn-cli connect --cc NL

# Verify connection
protonvpn-cli status
```

### 2. Verify Environment

```bash
# Check .env file exists
cat ~/apps/polymoney/.env

# Should contain:
# - POLYGON_PRIVATE_KEY
# - DEEPSEEK_API_KEY
# - NEWS_API_KEY
# - TELEGRAM_BOT_TOKEN
# - TELEGRAM_CHAT_ID
# - REDIS_URL
# etc.
```

### 3. Test the Bot

```bash
cd ~/apps/polymoney
source venv/bin/activate

# Dry run (validates connections)
python -m bot.main --dry-run

# Test run (simulation mode)
python -m bot.main --simulate
```

### 4. Start 24/7 Service

```bash
# Start the bot
sudo systemctl start polymoney

# Check status
sudo systemctl status polymoney

# Enable auto-start on boot
sudo systemctl enable polymoney

# View logs
tail -f /var/log/polymoney/bot.log
```

---

## Service Management

| Command | Description |
|---------|-------------|
| `sudo systemctl start polymoney` | Start the bot |
| `sudo systemctl stop polymoney` | Stop the bot |
| `sudo systemctl restart polymoney` | Restart the bot |
| `sudo systemctl status polymoney` | Check status |
| `sudo systemctl enable polymoney` | Enable auto-start |
| `sudo systemctl disable polymoney` | Disable auto-start |

## Log Files

| File | Description |
|------|-------------|
| `/var/log/polymoney/bot.log` | Main bot output |
| `/var/log/polymoney/error.log` | Error output |

```bash
# Live log monitoring
tail -f /var/log/polymoney/bot.log

# View last 100 lines
tail -100 /var/log/polymoney/bot.log

# Search for errors
grep -i error /var/log/polymoney/bot.log
```

---

## ProtonVPN Auto-Connect (Optional)

To automatically connect VPN on boot:

```bash
# Create VPN service
sudo tee /etc/systemd/system/protonvpn-autoconnect.service > /dev/null << 'EOF'
[Unit]
Description=ProtonVPN Auto-Connect
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/protonvpn-cli connect --cc NL
RemainAfterExit=yes
User=nate

[Install]
WantedBy=multi-user.target
EOF

# Enable
sudo systemctl daemon-reload
sudo systemctl enable protonvpn-autoconnect
```

---

## Troubleshooting

### Bot won't start
```bash
# Check service status
sudo systemctl status polymoney

# View recent logs
journalctl -u polymoney -n 50

# Check if .env exists
ls -la ~/apps/polymoney/.env
```

### VPN not connected
```bash
# Check VPN status
protonvpn-cli status

# Reconnect
protonvpn-cli disconnect
protonvpn-cli connect --cc NL
```

### Python import errors
```bash
cd ~/apps/polymoney
source venv/bin/activate
pip install -e .
```

### Permission errors
```bash
sudo chown -R nate:nate ~/apps/polymoney
sudo chown -R nate:nate /var/log/polymoney
```

---

## File Structure on Server

```
/home/nate/apps/polymoney/
├── .env                    # Environment configuration
├── src/bot/                # Bot source code
├── venv/                   # Python virtual environment
├── tests/                  # Test files
└── deploy/                 # Deployment scripts

/var/log/polymoney/
├── bot.log                 # Main log file
└── error.log              # Error log file

/etc/systemd/system/
└── polymoney.service       # Systemd service file
```

---

## Updating the Bot

To update with new code:

```bash
# Stop the service
sudo systemctl stop polymoney

# Transfer new files
# (from Windows)
scp -r /path/to/updated/files nate@NUK_IP:~/apps/polymoney/

# Or pull from git (if using)
cd ~/apps/polymoney && git pull

# Reinstall dependencies (if changed)
source venv/bin/activate
pip install -e .

# Restart
sudo systemctl start polymoney
```
