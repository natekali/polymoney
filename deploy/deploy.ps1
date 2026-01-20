# Polymoney Bot - Windows PowerShell Deployment Script
# This script deploys the bot to a remote Ubuntu server
#
# Usage: .\deploy.ps1 -Host "192.168.1.100"

param(
    [Parameter(Mandatory=$true)]
    [string]$HostIP,

    [string]$User = "nate",

    [string]$Password = "natekali"
)

$ErrorActionPreference = "Stop"
$RemoteAppDir = "/home/$User/apps/polymoney"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host " POLYMONEY BOT - DEPLOYMENT TO NUK SERVER" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "Target: $User@$HostIP"
Write-Host "Project: $ProjectRoot"
Write-Host ""

# Check if we're in the right directory
if (-not (Test-Path "$ProjectRoot\src\bot\main.py")) {
    Write-Host "ERROR: Cannot find project files. Run from the deploy folder." -ForegroundColor Red
    exit 1
}

# Check for OpenSSH
Write-Host "[1/7] Checking SSH availability..." -ForegroundColor Yellow
try {
    $sshVersion = ssh -V 2>&1
    Write-Host "  SSH: OK" -ForegroundColor Green
} catch {
    Write-Host "  ERROR: SSH not found. Enable OpenSSH in Windows Features." -ForegroundColor Red
    exit 1
}

# Test SSH connection
Write-Host "`n[2/7] Testing SSH connection..." -ForegroundColor Yellow
Write-Host "  You may be prompted for password: $Password"

try {
    $testResult = echo "exit" | ssh -o StrictHostKeyChecking=no -o BatchMode=no "$User@$HostIP" "echo 'Connected'" 2>&1
    if ($testResult -match "Connected") {
        Write-Host "  Connection: OK" -ForegroundColor Green
    }
} catch {
    Write-Host "  Note: Interactive password may be required" -ForegroundColor Yellow
}

# Create deployment package
Write-Host "`n[3/7] Creating deployment package..." -ForegroundColor Yellow
$TempDir = Join-Path $env:TEMP "polymoney_deploy"
if (Test-Path $TempDir) { Remove-Item -Recurse -Force $TempDir }
New-Item -ItemType Directory -Path $TempDir | Out-Null

# Copy files excluding unnecessary ones
$ExcludePatterns = @(
    "__pycache__", "*.pyc", ".git", ".pytest_cache", "venv", ".venv",
    "node_modules", "*.egg-info", ".mypy_cache", "htmlcov", ".coverage",
    "deploy"
)

function Copy-FilteredTree {
    param([string]$Source, [string]$Dest)

    Get-ChildItem -Path $Source | ForEach-Object {
        $exclude = $false
        foreach ($pattern in $ExcludePatterns) {
            if ($_.Name -like $pattern) { $exclude = $true; break }
        }

        if (-not $exclude) {
            if ($_.PSIsContainer) {
                $newDest = Join-Path $Dest $_.Name
                New-Item -ItemType Directory -Path $newDest -Force | Out-Null
                Copy-FilteredTree -Source $_.FullName -Dest $newDest
            } else {
                Copy-Item $_.FullName -Destination $Dest -Force
            }
        }
    }
}

Copy-FilteredTree -Source $ProjectRoot -Dest $TempDir
Write-Host "  Package created at: $TempDir" -ForegroundColor Green

# Transfer files via SCP
Write-Host "`n[4/7] Transferring files to server..." -ForegroundColor Yellow
Write-Host "  Creating remote directory..."
ssh "$User@$HostIP" "mkdir -p /home/$User/apps"

Write-Host "  Uploading files (this may take a few minutes)..."
scp -r "$TempDir" "${User}@${HostIP}:/home/$User/apps/"
Write-Host "  Files transferred" -ForegroundColor Green

# Create remote setup script
Write-Host "`n[5/7] Setting up remote environment..." -ForegroundColor Yellow
$SetupScript = @"
#!/bin/bash
set -e

echo "=== Updating system ==="
sudo apt update

echo "=== Installing Python 3.11 ==="
sudo apt install -y python3.11 python3.11-venv python3.11-dev python3-pip build-essential git curl wget

echo "=== Creating Python environment ==="
cd $RemoteAppDir
python3.11 -m venv venv
source venv/bin/activate
pip install --upgrade pip wheel setuptools

echo "=== Installing project dependencies ==="
pip install -e .

echo "=== Installing PyTorch (CPU) ==="
pip install torch --index-url https://download.pytorch.org/whl/cpu

echo "=== Creating log directory ==="
sudo mkdir -p /var/log/polymoney
sudo chown $User`:$User /var/log/polymoney

echo "=== Setup complete! ==="
"@

$SetupScript | ssh "$User@$HostIP" "cat > /tmp/setup_polymoney.sh && chmod +x /tmp/setup_polymoney.sh && /tmp/setup_polymoney.sh"

# Create systemd service
Write-Host "`n[6/7] Creating systemd service..." -ForegroundColor Yellow
$ServiceContent = @"
[Unit]
Description=Polymoney Trading Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$User
Group=$User
WorkingDirectory=$RemoteAppDir
Environment="PATH=$RemoteAppDir/venv/bin:/usr/local/bin:/usr/bin:/bin"
Environment="PYTHONUNBUFFERED=1"
ExecStart=$RemoteAppDir/venv/bin/python -m bot.main --live --yes
Restart=always
RestartSec=30
StandardOutput=append:/var/log/polymoney/bot.log
StandardError=append:/var/log/polymoney/error.log

[Install]
WantedBy=multi-user.target
"@

$ServiceContent | ssh "$User@$HostIP" "cat > /tmp/polymoney.service && sudo mv /tmp/polymoney.service /etc/systemd/system/ && sudo systemctl daemon-reload"
Write-Host "  Service created" -ForegroundColor Green

# Verify deployment
Write-Host "`n[7/7] Verifying deployment..." -ForegroundColor Yellow
ssh "$User@$HostIP" "cd $RemoteAppDir && source venv/bin/activate && python --version && python -c 'from bot.main import TradingBot; print(\"Imports OK\")'"
Write-Host "  Deployment verified" -ForegroundColor Green

# Cleanup
Remove-Item -Recurse -Force $TempDir

# Print next steps
Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host " DEPLOYMENT COMPLETE!" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host @"

Next steps (SSH into the server and run these):

1. Connect to server:
   ssh $User@$HostIP

2. Setup ProtonVPN:
   protonvpn-cli login
   protonvpn-cli connect --cc NL

3. Verify .env file:
   cat $RemoteAppDir/.env

4. Test the bot:
   cd $RemoteAppDir
   source venv/bin/activate
   python -m bot.main --dry-run

5. Start the service:
   sudo systemctl start polymoney
   sudo systemctl enable polymoney

6. Monitor:
   tail -f /var/log/polymoney/bot.log

"@ -ForegroundColor White
