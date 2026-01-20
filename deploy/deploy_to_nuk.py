#!/usr/bin/env python3
"""
Polymoney Bot - Remote Deployment Script
Deploys the bot to a remote Ubuntu server via SSH.

Usage:
    python deploy_to_nuk.py --host <IP_ADDRESS> [--user nate] [--password natekali]
"""

import argparse
import os
import sys
import subprocess
import tempfile
import shutil
from pathlib import Path

# Configuration
DEFAULT_USER = "nate"
DEFAULT_PASSWORD = "natekali"
REMOTE_APP_DIR = "/home/nate/apps/polymoney"
PROJECT_ROOT = Path(__file__).parent.parent


def run_command(cmd: list, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    """Run a command and optionally check for errors."""
    print(f"  Running: {' '.join(cmd)}")
    return subprocess.run(cmd, check=check, capture_output=capture, text=True)


def check_dependencies():
    """Check if required tools are installed."""
    print("\n[1/8] Checking local dependencies...")

    # Check for sshpass (for password-based SSH)
    try:
        run_command(["sshpass", "-V"], capture=True)
        print("  sshpass: OK")
    except FileNotFoundError:
        print("  ERROR: sshpass not found!")
        print("  Install with:")
        print("    - Windows (Git Bash): Download from https://github.com/xhcoding/sshpass-windows")
        print("    - Or use WSL: sudo apt install sshpass")
        print("    - Mac: brew install hudochenkov/sshpass/sshpass")
        return False

    # Check for rsync or scp
    try:
        run_command(["rsync", "--version"], capture=True)
        print("  rsync: OK")
    except FileNotFoundError:
        print("  rsync not found, will use scp instead")

    return True


def test_connection(host: str, user: str, password: str) -> bool:
    """Test SSH connection to the remote server."""
    print(f"\n[2/8] Testing SSH connection to {user}@{host}...")

    try:
        result = run_command(
            ["sshpass", "-p", password, "ssh", "-o", "StrictHostKeyChecking=no",
             f"{user}@{host}", "echo 'Connection successful'"],
            capture=True
        )
        print(f"  Connection: OK")
        return True
    except subprocess.CalledProcessError as e:
        print(f"  ERROR: Could not connect to {host}")
        print(f"  {e.stderr}")
        return False


def create_remote_dirs(host: str, user: str, password: str):
    """Create necessary directories on remote server."""
    print("\n[3/8] Creating remote directories...")

    commands = [
        f"mkdir -p {REMOTE_APP_DIR}",
        "sudo mkdir -p /var/log/polymoney",
        f"sudo chown {user}:{user} /var/log/polymoney",
    ]

    for cmd in commands:
        run_command([
            "sshpass", "-p", password, "ssh", "-o", "StrictHostKeyChecking=no",
            f"{user}@{host}", cmd
        ])

    print("  Directories created")


def transfer_files(host: str, user: str, password: str):
    """Transfer project files to remote server."""
    print("\n[4/8] Transferring project files...")

    # Create a temporary directory with files to transfer
    with tempfile.TemporaryDirectory() as tmpdir:
        tmppath = Path(tmpdir) / "polymoney"

        # Copy project files (excluding unnecessary ones)
        exclude_patterns = [
            '__pycache__', '*.pyc', '.git', '.pytest_cache',
            'venv', '.venv', 'node_modules', '*.egg-info',
            'deploy', '.mypy_cache', 'htmlcov', '.coverage'
        ]

        def should_copy(path: Path) -> bool:
            name = path.name
            for pattern in exclude_patterns:
                if pattern.startswith('*'):
                    if name.endswith(pattern[1:]):
                        return False
                elif name == pattern:
                    return False
            return True

        def copy_tree(src: Path, dst: Path):
            dst.mkdir(parents=True, exist_ok=True)
            for item in src.iterdir():
                if should_copy(item):
                    if item.is_dir():
                        copy_tree(item, dst / item.name)
                    else:
                        shutil.copy2(item, dst / item.name)

        print("  Preparing files...")
        copy_tree(PROJECT_ROOT, tmppath)

        # Use scp to transfer
        print(f"  Uploading to {host}...")
        run_command([
            "sshpass", "-p", password, "scp", "-r", "-o", "StrictHostKeyChecking=no",
            str(tmppath), f"{user}@{host}:/home/{user}/apps/"
        ])

    print("  Files transferred")


def install_system_deps(host: str, user: str, password: str):
    """Install system dependencies on remote server."""
    print("\n[5/8] Installing system dependencies...")

    script = """
set -e

echo "Updating package list..."
sudo apt update

echo "Installing Python 3.11..."
sudo apt install -y python3.11 python3.11-venv python3.11-dev python3-pip

echo "Installing build tools..."
sudo apt install -y build-essential git curl wget

echo "Installing ProtonVPN..."
if [ ! -f /etc/apt/sources.list.d/protonvpn-stable.list ]; then
    wget -q https://repo.protonvpn.com/debian/dists/stable/main/binary-all/protonvpn-stable-release_1.0.3-3_all.deb -O /tmp/protonvpn.deb
    sudo dpkg -i /tmp/protonvpn.deb || true
    sudo apt update
fi
sudo apt install -y protonvpn-cli || echo "ProtonVPN may need manual setup"

echo "System dependencies installed!"
"""

    run_command([
        "sshpass", "-p", password, "ssh", "-o", "StrictHostKeyChecking=no",
        f"{user}@{host}", script
    ])


def setup_python_env(host: str, user: str, password: str):
    """Setup Python virtual environment and install dependencies."""
    print("\n[6/8] Setting up Python environment...")

    script = f"""
set -e
cd {REMOTE_APP_DIR}

echo "Creating virtual environment..."
python3.11 -m venv venv

echo "Activating venv and upgrading pip..."
source venv/bin/activate
pip install --upgrade pip wheel setuptools

echo "Installing project dependencies..."
pip install -e .

echo "Installing PyTorch (CPU version for server)..."
pip install torch --index-url https://download.pytorch.org/whl/cpu

echo "Python environment ready!"
python --version
pip list | head -20
"""

    run_command([
        "sshpass", "-p", password, "ssh", "-o", "StrictHostKeyChecking=no",
        f"{user}@{host}", script
    ])


def setup_systemd_service(host: str, user: str, password: str):
    """Create and enable systemd service for 24/7 operation."""
    print("\n[7/8] Setting up systemd service...")

    service_content = f"""[Unit]
Description=Polymoney Trading Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User={user}
Group={user}
WorkingDirectory={REMOTE_APP_DIR}
Environment="PATH={REMOTE_APP_DIR}/venv/bin:/usr/local/bin:/usr/bin:/bin"
Environment="PYTHONUNBUFFERED=1"
ExecStart={REMOTE_APP_DIR}/venv/bin/python -m bot.main --live --yes
Restart=always
RestartSec=30
StartLimitIntervalSec=300
StartLimitBurst=5

# Logging
StandardOutput=append:/var/log/polymoney/bot.log
StandardError=append:/var/log/polymoney/error.log

# Security
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=/var/log/polymoney {REMOTE_APP_DIR}

[Install]
WantedBy=multi-user.target
"""

    logrotate_content = """/var/log/polymoney/*.log {
    daily
    rotate 14
    compress
    delaycompress
    missingok
    notifempty
    create 644 nate nate
    postrotate
        systemctl reload polymoney > /dev/null 2>&1 || true
    endscript
}
"""

    # Create service file
    script = f"""
set -e

echo "Creating systemd service..."
cat > /tmp/polymoney.service << 'SERVICEEOF'
{service_content}
SERVICEEOF

sudo mv /tmp/polymoney.service /etc/systemd/system/polymoney.service
sudo chmod 644 /etc/systemd/system/polymoney.service

echo "Creating logrotate config..."
cat > /tmp/polymoney-logrotate << 'LOGEOF'
{logrotate_content}
LOGEOF

sudo mv /tmp/polymoney-logrotate /etc/logrotate.d/polymoney
sudo chmod 644 /etc/logrotate.d/polymoney

echo "Reloading systemd..."
sudo systemctl daemon-reload

echo "Service created (not started yet - configure VPN first)"
"""

    run_command([
        "sshpass", "-p", password, "ssh", "-o", "StrictHostKeyChecking=no",
        f"{user}@{host}", script
    ])


def verify_deployment(host: str, user: str, password: str) -> bool:
    """Verify the deployment is working."""
    print("\n[8/8] Verifying deployment...")

    script = f"""
set -e
cd {REMOTE_APP_DIR}
source venv/bin/activate

echo "=== Checking Python ==="
python --version

echo ""
echo "=== Checking .env file ==="
if [ -f .env ]; then
    echo ".env exists"
    grep -c "=" .env | xargs -I {{}} echo "Contains {{}} variables"
else
    echo "WARNING: .env file missing!"
fi

echo ""
echo "=== Testing imports ==="
python -c "from bot.main import TradingBot; print('Imports OK')"

echo ""
echo "=== Dry run test ==="
timeout 10 python -m bot.main --dry-run || echo "Dry run completed (or timed out)"

echo ""
echo "=== Service status ==="
sudo systemctl status polymoney --no-pager || echo "Service not started yet"
"""

    try:
        run_command([
            "sshpass", "-p", password, "ssh", "-o", "StrictHostKeyChecking=no",
            f"{user}@{host}", script
        ])
        return True
    except subprocess.CalledProcessError:
        return False


def print_next_steps(host: str, user: str):
    """Print manual steps needed after deployment."""
    print("\n" + "="*60)
    print(" DEPLOYMENT COMPLETE!")
    print("="*60)
    print(f"""
Next steps (do these manually on the server):

1. SSH into the server:
   ssh {user}@{host}

2. Configure ProtonVPN (one-time setup):
   protonvpn-cli login
   protonvpn-cli connect --cc NL
   protonvpn-cli status

3. Verify .env file exists and is correct:
   cat {REMOTE_APP_DIR}/.env

4. Test the bot manually first:
   cd {REMOTE_APP_DIR}
   source venv/bin/activate
   python -m bot.main --dry-run

5. Start the service:
   sudo systemctl start polymoney
   sudo systemctl status polymoney

6. Enable auto-start on boot:
   sudo systemctl enable polymoney

7. Monitor logs:
   tail -f /var/log/polymoney/bot.log

Useful commands:
   sudo systemctl start polymoney    # Start bot
   sudo systemctl stop polymoney     # Stop bot
   sudo systemctl restart polymoney  # Restart bot
   sudo systemctl status polymoney   # Check status
   journalctl -u polymoney -f        # View systemd logs
""")


def main():
    parser = argparse.ArgumentParser(description="Deploy Polymoney Bot to remote server")
    parser.add_argument("--host", required=True, help="IP address of the NUK server")
    parser.add_argument("--user", default=DEFAULT_USER, help=f"SSH username (default: {DEFAULT_USER})")
    parser.add_argument("--password", default=DEFAULT_PASSWORD, help="SSH password")
    parser.add_argument("--skip-deps", action="store_true", help="Skip system dependency installation")

    args = parser.parse_args()

    print("="*60)
    print(" POLYMONEY BOT - REMOTE DEPLOYMENT")
    print("="*60)
    print(f"Target: {args.user}@{args.host}")
    print(f"Remote path: {REMOTE_APP_DIR}")

    # Check local dependencies
    if not check_dependencies():
        sys.exit(1)

    # Test SSH connection
    if not test_connection(args.host, args.user, args.password):
        sys.exit(1)

    # Create remote directories
    create_remote_dirs(args.host, args.user, args.password)

    # Transfer files
    transfer_files(args.host, args.user, args.password)

    # Install system dependencies
    if not args.skip_deps:
        install_system_deps(args.host, args.user, args.password)

    # Setup Python environment
    setup_python_env(args.host, args.user, args.password)

    # Setup systemd service
    setup_systemd_service(args.host, args.user, args.password)

    # Verify deployment
    verify_deployment(args.host, args.user, args.password)

    # Print next steps
    print_next_steps(args.host, args.user)


if __name__ == "__main__":
    main()
