#!/bin/bash
#
# Polymoney Bot - Server Setup Script
# Run this script ON the NUK server after transferring the project files
#
# Usage:
#   chmod +x server_setup.sh
#   ./server_setup.sh
#

set -e

# Configuration
APP_DIR="/home/$(whoami)/apps/polymoney"
LOG_DIR="/var/log/polymoney"
USER=$(whoami)

echo "============================================================"
echo " POLYMONEY BOT - SERVER SETUP"
echo "============================================================"
echo "User: $USER"
echo "App Directory: $APP_DIR"
echo ""

# Check if running as correct user
if [ "$USER" = "root" ]; then
    echo "ERROR: Don't run this script as root!"
    echo "Run as: nate"
    exit 1
fi

# Check if project exists
if [ ! -f "$APP_DIR/pyproject.toml" ]; then
    echo "ERROR: Project files not found at $APP_DIR"
    echo "Please transfer the project files first."
    exit 1
fi

echo "[1/8] Updating system packages..."
sudo apt update

echo ""
echo "[2/8] Installing system dependencies..."
sudo apt install -y \
    python3 \
    python3-venv \
    python3-dev \
    python3-pip \
    build-essential \
    git \
    curl \
    wget \
    redis-tools

echo ""
echo "[3/8] Installing ProtonVPN..."
if [ ! -f /etc/apt/sources.list.d/protonvpn-stable.list ]; then
    wget -q https://repo.protonvpn.com/debian/dists/stable/main/binary-all/protonvpn-stable-release_1.0.3-3_all.deb -O /tmp/protonvpn.deb
    sudo dpkg -i /tmp/protonvpn.deb || true
    sudo apt update
fi
sudo apt install -y protonvpn-cli || echo "ProtonVPN installed (may need manual login)"

echo ""
echo "[4/8] Creating Python virtual environment..."
cd "$APP_DIR"
python3.11 -m venv venv
source venv/bin/activate

echo ""
echo "[5/8] Installing Python dependencies..."
pip install --upgrade pip wheel setuptools
pip install -e .

echo ""
echo "[6/8] Installing PyTorch (CPU version)..."
pip install torch --index-url https://download.pytorch.org/whl/cpu

echo ""
echo "[7/8] Setting up logging..."
sudo mkdir -p "$LOG_DIR"
sudo chown "$USER:$USER" "$LOG_DIR"

# Create logrotate config
sudo tee /etc/logrotate.d/polymoney > /dev/null << 'EOF'
/var/log/polymoney/*.log {
    daily
    rotate 14
    compress
    delaycompress
    missingok
    notifempty
    create 644 nate nate
}
EOF

echo ""
echo "[8/8] Creating systemd service..."
sudo tee /etc/systemd/system/polymoney.service > /dev/null << EOF
[Unit]
Description=Polymoney Trading Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
Group=$USER
WorkingDirectory=$APP_DIR
Environment="PATH=$APP_DIR/venv/bin:/usr/local/bin:/usr/bin:/bin"
Environment="PYTHONUNBUFFERED=1"
ExecStart=$APP_DIR/venv/bin/python -m bot.main --live --yes
Restart=always
RestartSec=30
StartLimitIntervalSec=300
StartLimitBurst=5
StandardOutput=append:/var/log/polymoney/bot.log
StandardError=append:/var/log/polymoney/error.log

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload

echo ""
echo "============================================================"
echo " SETUP COMPLETE!"
echo "============================================================"
echo ""
echo "Next steps:"
echo ""
echo "1. Configure ProtonVPN (required for Polymarket access):"
echo "   protonvpn-cli login"
echo "   protonvpn-cli connect --cc NL"
echo "   protonvpn-cli status"
echo ""
echo "2. Verify .env file contains all required keys:"
echo "   cat $APP_DIR/.env"
echo ""
echo "3. Test the bot manually:"
echo "   cd $APP_DIR"
echo "   source venv/bin/activate"
echo "   python -m bot.main --dry-run"
echo ""
echo "4. Start the service:"
echo "   sudo systemctl start polymoney"
echo "   sudo systemctl status polymoney"
echo ""
echo "5. Enable auto-start on boot:"
echo "   sudo systemctl enable polymoney"
echo ""
echo "6. Monitor logs:"
echo "   tail -f /var/log/polymoney/bot.log"
echo ""
echo "============================================================"
