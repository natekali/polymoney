#!/bin/bash
# Disable IPv6 to prevent VPN leaks
# This ensures all traffic goes through the IPv4 VPN tunnel

echo "Disabling IPv6..."

# Disable IPv6 via sysctl
sudo sysctl -w net.ipv6.conf.all.disable_ipv6=1
sudo sysctl -w net.ipv6.conf.default.disable_ipv6=1
sudo sysctl -w net.ipv6.conf.lo.disable_ipv6=1

# Make it persistent
echo "Making changes persistent..."
grep -q "net.ipv6.conf.all.disable_ipv6" /etc/sysctl.conf || echo "net.ipv6.conf.all.disable_ipv6=1" | sudo tee -a /etc/sysctl.conf
grep -q "net.ipv6.conf.default.disable_ipv6" /etc/sysctl.conf || echo "net.ipv6.conf.default.disable_ipv6=1" | sudo tee -a /etc/sysctl.conf
grep -q "net.ipv6.conf.lo.disable_ipv6" /etc/sysctl.conf || echo "net.ipv6.conf.lo.disable_ipv6=1" | sudo tee -a /etc/sysctl.conf

echo "IPv6 disabled. Verifying..."
ip -6 addr show 2>/dev/null | grep -q "inet6" && echo "WARNING: IPv6 addresses still present" || echo "OK: No IPv6 addresses found"

echo "Testing external IP..."
curl -s https://ipinfo.io/json | python3 -c "import sys,json;d=json.load(sys.stdin);print(f'IP: {d.get(\"ip\")}\nOrg: {d.get(\"org\")}\nLocation: {d.get(\"city\")}, {d.get(\"country\")}')"
