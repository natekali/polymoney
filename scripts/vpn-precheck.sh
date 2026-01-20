#!/bin/bash
# VPN Pre-Check Script for Polymoney Bot
# This script ensures VPN is connected before the bot starts
# Exit code 0 = VPN ready, Exit code 1 = VPN failed

LOGFILE="/var/log/polymoney/vpn-precheck.log"
MAX_RETRIES=5
RETRY_DELAY=10

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOGFILE" 2>/dev/null || echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1"
}

check_vpn_connected() {
    # Check if WireGuard interface is up
    if ! ip link show | grep -q "protonvpn.*UP"; then
        return 1
    fi

    # Verify traffic is routing through VPN
    local ip_org
    ip_org=$(curl -s --max-time 10 https://ipinfo.io/org 2>/dev/null || echo "")

    # ProtonVPN uses various hosting providers
    if [[ "$ip_org" == *"Proton"* ]] || [[ "$ip_org" == *"WorldStream"* ]] || [[ "$ip_org" == *"M247"* ]] || [[ "$ip_org" == *"Datacamp"* ]] || [[ "$ip_org" == *"Privex"* ]]; then
        return 0
    fi

    # Also check if we're on a non-local IP and WireGuard is active
    if ip link show | grep -q "protonvpn.*UP" && wg show 2>/dev/null | grep -q "latest handshake"; then
        return 0
    fi

    return 1
}

start_vpn() {
    log "Starting VPN connection..."

    # Find the config
    local config_name
    config_name=$(ls /etc/wireguard/protonvpn*.conf 2>/dev/null | head -1 | xargs basename 2>/dev/null | sed 's/.conf$//')

    if [ -z "$config_name" ]; then
        log "ERROR: No ProtonVPN WireGuard config found in /etc/wireguard/"
        return 1
    fi

    # Bring down any existing connection first
    wg-quick down "$config_name" 2>/dev/null || true
    sleep 2

    # Start the VPN
    if wg-quick up "$config_name" 2>&1; then
        sleep 5
        return 0
    fi

    return 1
}

main() {
    log "=== VPN Pre-Check Starting ==="

    for attempt in $(seq 1 $MAX_RETRIES); do
        log "Check attempt $attempt of $MAX_RETRIES"

        if check_vpn_connected; then
            log "VPN is connected and verified"
            # Log the current IP
            curl -s https://ipinfo.io/json 2>/dev/null | python3 -c "
import sys, json
try:
    d=json.load(sys.stdin)
    print(f'  IP: {d.get(\"ip\")} | Org: {d.get(\"org\")} | Location: {d.get(\"city\")}, {d.get(\"country\")}')
except:
    pass
" | tee -a "$LOGFILE" 2>/dev/null || true
            log "=== VPN Pre-Check PASSED ==="
            exit 0
        fi

        log "VPN not connected, attempting to start..."

        if start_vpn; then
            sleep 3
            if check_vpn_connected; then
                log "VPN started successfully"
                log "=== VPN Pre-Check PASSED ==="
                exit 0
            fi
        fi

        if [ $attempt -lt $MAX_RETRIES ]; then
            log "Waiting ${RETRY_DELAY}s before next attempt..."
            sleep $RETRY_DELAY
        fi
    done

    log "=== VPN Pre-Check FAILED after $MAX_RETRIES attempts ==="
    exit 1
}

main "$@"
