#!/bin/bash
# ProtonVPN CLI Setup Script for Polymoney Bot
# This script initializes and configures ProtonVPN CLI for automated use

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="$HOME/.pvpn-cli"

echo "=========================================="
echo "ProtonVPN CLI Setup for Polymoney Bot"
echo "=========================================="
echo ""

# Check if protonvpn-cli is installed
if ! command -v protonvpn &> /dev/null; then
    echo "[ERROR] protonvpn-cli is not installed."
    echo "Install it with: pip install protonvpn-cli"
    exit 1
fi

echo "[INFO] ProtonVPN CLI found at: $(which protonvpn)"
echo ""

# Check current initialization status
if [ -f "$CONFIG_DIR/pvpn-cli.cfg" ]; then
    INITIALIZED=$(grep "initialized" "$CONFIG_DIR/pvpn-cli.cfg" | cut -d'=' -f2 | tr -d ' ')
    if [ "$INITIALIZED" = "1" ]; then
        echo "[INFO] ProtonVPN CLI is already initialized."
        echo ""
        protonvpn status || true
        echo ""
        read -p "Do you want to re-initialize? (y/N): " REINIT
        if [ "$REINIT" != "y" ] && [ "$REINIT" != "Y" ]; then
            echo "[INFO] Skipping initialization."
        else
            echo "[INFO] Re-initializing..."
            sudo protonvpn init
        fi
    else
        echo "[INFO] ProtonVPN CLI needs initialization."
        echo ""
        echo "You'll need your OpenVPN credentials from:"
        echo "  https://account.protonvpn.com/account#openvpn"
        echo ""
        echo "Note: These are NOT your regular Proton account credentials!"
        echo ""
        read -p "Press Enter to continue with initialization..."
        sudo protonvpn init
    fi
else
    echo "[INFO] No configuration found. Starting initialization..."
    echo ""
    echo "You'll need your OpenVPN credentials from:"
    echo "  https://account.protonvpn.com/account#openvpn"
    echo ""
    echo "Note: These are NOT your regular Proton account credentials!"
    echo ""
    read -p "Press Enter to continue with initialization..."
    sudo protonvpn init
fi

echo ""
echo "=========================================="
echo "Testing Connection"
echo "=========================================="

# Test connection
echo "[INFO] Connecting to fastest server..."
sudo protonvpn connect -f

sleep 3

# Verify connection
echo ""
echo "[INFO] Checking connection status..."
protonvpn status

echo ""
echo "[INFO] Verifying IP..."
curl -s https://ipinfo.io/json | python3 -c "import sys, json; d=json.load(sys.stdin); print(f'IP: {d.get(\"ip\")}\nOrg: {d.get(\"org\")}\nCity: {d.get(\"city\")}, {d.get(\"country\")}')"

echo ""
echo "=========================================="
echo "Setup Complete!"
echo "=========================================="
echo ""
echo "Next steps:"
echo "1. Install the systemd service:"
echo "   sudo cp $SCRIPT_DIR/protonvpn-autoconnect.service /etc/systemd/system/"
echo "   sudo systemctl daemon-reload"
echo "   sudo systemctl enable protonvpn-autoconnect.service"
echo ""
echo "2. To manually control the VPN:"
echo "   sudo protonvpn connect -f   # Connect to fastest"
echo "   sudo protonvpn disconnect   # Disconnect"
echo "   protonvpn status            # Check status"
echo ""
echo "3. The polymoney bot will automatically use the VPN when connected."
echo ""
