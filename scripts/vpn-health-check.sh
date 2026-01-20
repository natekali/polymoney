#!/bin/bash
# VPN Health Check Script for Polymoney Bot
# Checks VPN status and reconnects if needed

LOGFILE="/home/nate/apps/polymoney/logs/vpn-health.log"
WG_CONFIG_DIR="/etc/wireguard"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOGFILE"
}

check_vpn_connected() {
    # Check if WireGuard interface is up
    if ! sudo wg show 2>/dev/null | grep -q "interface"; then
        return 1
    fi

    # Verify we're getting a VPN IP
    local ip_info
    ip_info=$(curl -s --max-time 10 https://ipinfo.io/org 2>/dev/null || echo "")

    if [[ "$ip_info" == *"Proton"* ]] || [[ "$ip_info" == *"M247"* ]] || [[ "$ip_info" == *"Datacamp"* ]]; then
        return 0  # Connected to VPN
    fi

    return 1  # Not connected or wrong IP
}

reconnect_vpn() {
    log "Attempting VPN reconnection..."

    # Find the config
    local config_name
    config_name=$(ls "$WG_CONFIG_DIR"/protonvpn*.conf 2>/dev/null | head -1 | xargs basename | sed 's/.conf$//')

    if [ -z "$config_name" ]; then
        log "ERROR: No ProtonVPN WireGuard config found"
        return 1
    fi

    # Try to bring down existing connection
    sudo wg-quick down "$config_name" 2>/dev/null || true
    sleep 2

    # Bring up connection
    if sudo wg-quick up "$config_name" 2>&1; then
        sleep 5
        if check_vpn_connected; then
            log "VPN reconnected successfully"
            return 0
        fi
    fi

    log "VPN reconnection failed"
    return 1
}

main() {
    mkdir -p "$(dirname "$LOGFILE")"

    if check_vpn_connected; then
        log "VPN OK - Connected"
        # Print IP info
        curl -s https://ipinfo.io/json 2>/dev/null | python3 -c "
import sys, json
try:
    d=json.load(sys.stdin)
    print(f'  IP: {d.get(\"ip\")} | Org: {d.get(\"org\")} | Location: {d.get(\"city\")}, {d.get(\"country\")}')
except:
    pass
" | tee -a "$LOGFILE"
        exit 0
    else
        log "VPN DISCONNECTED - Attempting reconnect..."
        if reconnect_vpn; then
            exit 0
        else
            exit 1
        fi
    fi
}

main "$@"
