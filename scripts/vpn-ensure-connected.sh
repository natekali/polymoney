#!/bin/bash
# VPN Connection Ensure Script
# Use this to verify/restore VPN connection before starting the bot
# Can be called from bot startup scripts or cron

set -e

LOGFILE="/home/nate/apps/polymoney/logs/vpn-monitor.log"
MAX_RETRIES=3
RETRY_DELAY=10

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOGFILE"
}

check_vpn_connected() {
    # Check if VPN is connected by looking for ProtonVPN in IP info
    local ip_info
    ip_info=$(curl -s --max-time 10 https://ipinfo.io/org 2>/dev/null || echo "")

    if [[ "$ip_info" == *"Proton"* ]] || [[ "$ip_info" == *"M247"* ]] || [[ "$ip_info" == *"Datacamp"* ]]; then
        return 0  # Connected to VPN
    fi

    # Also check protonvpn status
    if protonvpn status 2>/dev/null | grep -q "Status:.*Connected"; then
        return 0
    fi

    return 1  # Not connected
}

connect_vpn() {
    log "Attempting to connect to ProtonVPN..."

    # First disconnect any stale connection
    sudo protonvpn disconnect 2>/dev/null || true
    sleep 2

    # Connect to fastest server
    if sudo protonvpn connect -f; then
        sleep 5
        if check_vpn_connected; then
            log "Successfully connected to ProtonVPN"
            return 0
        fi
    fi

    return 1
}

main() {
    mkdir -p "$(dirname "$LOGFILE")"

    log "=== VPN Connection Check ==="

    if check_vpn_connected; then
        log "VPN is connected"
        # Print current IP for logging
        curl -s https://ipinfo.io/json 2>/dev/null | python3 -c "
import sys, json
try:
    d=json.load(sys.stdin)
    print(f'  IP: {d.get(\"ip\")} | Org: {d.get(\"org\")} | Location: {d.get(\"city\")}, {d.get(\"country\")}')
except:
    pass
" | tee -a "$LOGFILE"
        exit 0
    fi

    log "VPN not connected. Attempting to connect..."

    for i in $(seq 1 $MAX_RETRIES); do
        log "Connection attempt $i of $MAX_RETRIES"

        if connect_vpn; then
            log "VPN connection established successfully"
            exit 0
        fi

        if [ $i -lt $MAX_RETRIES ]; then
            log "Connection failed. Waiting ${RETRY_DELAY}s before retry..."
            sleep $RETRY_DELAY
        fi
    done

    log "ERROR: Failed to establish VPN connection after $MAX_RETRIES attempts"
    exit 1
}

# Run main function
main "$@"
