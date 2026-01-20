# Polymarket Bot Setup Script for Windows

Write-Host "======================================"
Write-Host "  Polymarket Bot Setup"
Write-Host "======================================"

# Check Python version
$pythonVersion = python --version 2>&1
Write-Host "Python version: $pythonVersion"

if (-not ($pythonVersion -match "3\.1[1-9]|3\.[2-9][0-9]")) {
    Write-Host "ERROR: Python 3.11+ is required." -ForegroundColor Red
    exit 1
}

# Create virtual environment
Write-Host ""
Write-Host "Creating virtual environment..."
python -m venv venv

# Activate virtual environment
Write-Host "Activating virtual environment..."
.\venv\Scripts\Activate.ps1

# Install dependencies
Write-Host ""
Write-Host "Installing dependencies..."
pip install --upgrade pip
pip install -r requirements.txt

# Create .env if it doesn't exist
if (-not (Test-Path .env)) {
    Write-Host ""
    Write-Host "Creating .env from template..."
    Copy-Item .env.example .env
    Write-Host "IMPORTANT: Edit .env with your API keys before running the bot!" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "======================================"
Write-Host "  Setup Complete!"
Write-Host "======================================"
Write-Host ""
Write-Host "Next steps:"
Write-Host "1. Edit .env with your API credentials"
Write-Host "2. Activate the virtual environment:"
Write-Host "   .\venv\Scripts\Activate.ps1"
Write-Host "3. Run in simulation mode:"
Write-Host "   cd src; python -m bot.main --simulate"
Write-Host ""
