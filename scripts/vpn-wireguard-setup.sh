#!/bin/bash
# ProtonVPN WireGuard Setup Script for Polymoney Bot
# This script helps configure WireGuard for automated VPN use

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WG_CONFIG_DIR="/etc/wireguard"
POLYMONEY_VPN_DIR="/home/nate/apps/polymoney/vpn-configs"

echo "=========================================="
echo "ProtonVPN WireGuard Setup for Polymoney"
echo "=========================================="
echo ""

# Check if WireGuard is installed
if ! command -v wg &> /dev/null; then
    echo "[ERROR] WireGuard is not installed."
    echo "Install with: sudo apt install wireguard wireguard-tools"
    exit 1
fi

echo "[INFO] WireGuard found at: $(which wg)"
echo ""

# Check for existing configs
if ls "$WG_CONFIG_DIR"/protonvpn*.conf 1> /dev/null 2>&1; then
    echo "[INFO] Found existing WireGuard configs:"
    ls -la "$WG_CONFIG_DIR"/protonvpn*.conf 2>/dev/null || true
    echo ""
fi

# Check for downloaded config in polymoney dir
if ls "$POLYMONEY_VPN_DIR"/*.conf 1> /dev/null 2>&1; then
    echo "[INFO] Found config files in $POLYMONEY_VPN_DIR:"
    ls -la "$POLYMONEY_VPN_DIR"/*.conf
    echo ""

    read -p "Do you want to install these configs? (Y/n): " INSTALL
    if [ "$INSTALL" != "n" ] && [ "$INSTALL" != "N" ]; then
        for conf in "$POLYMONEY_VPN_DIR"/*.conf; do
            filename=$(basename "$conf")
            # Rename to protonvpn-X.conf format
            newname="protonvpn-${filename}"
            echo "[INFO] Installing $filename as $newname..."
            sudo cp "$conf" "$WG_CONFIG_DIR/$newname"
            sudo chmod 600 "$WG_CONFIG_DIR/$newname"
        done
        echo "[INFO] Configs installed!"
    fi
else
    echo "=========================================="
    echo "STEP 1: Download WireGuard Configuration"
    echo "=========================================="
    echo ""
    echo "1. Open: https://account.protonvpn.com/downloads#wireguard-configuration"
    echo ""
    echo "2. Create a new configuration:"
    echo "   - Name: polymoney-bot (or any name)"
    echo "   - Platform: Linux"
    echo "   - Select a US server (recommended for Polymarket)"
    echo "   - Click 'Create'"
    echo ""
    echo "3. Download the .conf file"
    echo ""
    echo "4. Save it to: $POLYMONEY_VPN_DIR/"
    echo ""
    echo "5. Re-run this script to install the config"
    echo ""

    mkdir -p "$POLYMONEY_VPN_DIR"
    echo "[INFO] Created directory: $POLYMONEY_VPN_DIR"
    echo ""
    echo "After downloading, place your .conf file there and run this script again."
    exit 0
fi

echo ""
echo "=========================================="
echo "STEP 2: Test Connection"
echo "=========================================="

# Find the first protonvpn config
CONFIG_NAME=$(ls "$WG_CONFIG_DIR"/protonvpn*.conf 2>/dev/null | head -1 | xargs basename | sed 's/.conf$//')

if [ -z "$CONFIG_NAME" ]; then
    echo "[ERROR] No ProtonVPN config found in $WG_CONFIG_DIR"
    exit 1
fi

echo "[INFO] Testing connection with config: $CONFIG_NAME"
echo ""

# Try to connect
echo "[INFO] Bringing up WireGuard interface..."
sudo wg-quick up "$CONFIG_NAME" 2>&1 || {
    echo "[WARN] Connection may have issues. Checking status..."
}

sleep 3

# Check connection
echo ""
echo "[INFO] Checking connection status..."
sudo wg show 2>/dev/null || echo "[WARN] No WireGuard interface active"

echo ""
echo "[INFO] Checking IP address..."
IP_INFO=$(curl -s --max-time 10 https://ipinfo.io/json 2>/dev/null || echo '{"error": "timeout"}')
echo "$IP_INFO" | python3 -c "
import sys, json
try:
    d=json.load(sys.stdin)
    if 'error' in d:
        print(f'[WARN] Could not get IP info: {d[\"error\"]}')
    else:
        org = d.get('org', 'unknown')
        is_vpn = 'Proton' in org or 'M247' in org or 'Datacamp' in org
        status = '✓ VPN ACTIVE' if is_vpn else '✗ VPN NOT ACTIVE'
        print(f'{status}')
        print(f'  IP: {d.get(\"ip\")}')
        print(f'  Org: {org}')
        print(f'  Location: {d.get(\"city\")}, {d.get(\"country\")}')
except Exception as e:
    print(f'[ERROR] {e}')
"

echo ""
echo "=========================================="
echo "STEP 3: Install Systemd Service"
echo "=========================================="
echo ""
echo "To enable auto-connect on boot, run:"
echo ""
echo "  sudo cp $SCRIPT_DIR/protonvpn-wireguard.service /etc/systemd/system/"
echo "  sudo systemctl daemon-reload"
echo "  sudo systemctl enable protonvpn-wireguard.service"
echo "  sudo systemctl start protonvpn-wireguard.service"
echo ""
echo "=========================================="
echo "Manual Commands"
echo "=========================================="
echo ""
echo "Connect:    sudo wg-quick up $CONFIG_NAME"
echo "Disconnect: sudo wg-quick down $CONFIG_NAME"
echo "Status:     sudo wg show"
echo ""
