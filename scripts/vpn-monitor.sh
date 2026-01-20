#!/bin/bash
# VPN Monitor Script - Runs as a daemon to maintain VPN connection
# Use with: nohup ./vpn-monitor.sh &
# Or install as a systemd service

LOGFILE="/home/nate/apps/polymoney/logs/vpn-monitor.log"
CHECK_INTERVAL=60  # Check every 60 seconds
RECONNECT_DELAY=30

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOGFILE"
}

check_vpn_connected() {
    local ip_info
    ip_info=$(curl -s --max-time 10 https://ipinfo.io/org 2>/dev/null || echo "")

    if [[ "$ip_info" == *"Proton"* ]] || [[ "$ip_info" == *"M247"* ]] || [[ "$ip_info" == *"Datacamp"* ]]; then
        return 0
    fi

    if protonvpn status 2>/dev/null | grep -q "Status:.*Connected"; then
        return 0
    fi

    return 1
}

reconnect_vpn() {
    log "VPN disconnected! Attempting reconnection..."

    # Try reconnect first (faster if previous server info exists)
    if sudo protonvpn reconnect 2>/dev/null; then
        sleep 5
        if check_vpn_connected; then
            log "Reconnected successfully"
            return 0
        fi
    fi

    # Fall back to fresh connection
    sudo protonvpn disconnect 2>/dev/null || true
    sleep 2

    if sudo protonvpn connect -f 2>/dev/null; then
        sleep 5
        if check_vpn_connected; then
            log "Connected to fastest server"
            return 0
        fi
    fi

    log "Failed to reconnect"
    return 1
}

main() {
    mkdir -p "$(dirname "$LOGFILE")"

    log "=== VPN Monitor Started ==="
    log "Check interval: ${CHECK_INTERVAL}s"

    # Initial connection check
    if ! check_vpn_connected; then
        reconnect_vpn
    fi

    while true; do
        sleep $CHECK_INTERVAL

        if ! check_vpn_connected; then
            reconnect_vpn

            # If reconnect failed, wait longer before next attempt
            if ! check_vpn_connected; then
                log "Waiting ${RECONNECT_DELAY}s before next attempt..."
                sleep $RECONNECT_DELAY
            fi
        fi
    done
}

# Handle signals
trap 'log "Monitor stopping..."; exit 0' SIGTERM SIGINT

main "$@"
