#!/bin/bash
# Polymarket Bot Setup Script for Linux/Mac

set -e

echo "======================================"
echo "  Polymarket Bot Setup"
echo "======================================"

# Check Python version
python_version=$(python3 --version 2>&1 | cut -d' ' -f2 | cut -d'.' -f1,2)
required_version="3.11"

if [ "$(printf '%s\n' "$required_version" "$python_version" | sort -V | head -n1)" != "$required_version" ]; then
    echo "ERROR: Python 3.11+ is required. Found: $python_version"
    exit 1
fi
echo "Python version: $python_version"

# Create virtual environment
echo ""
echo "Creating virtual environment..."
python3 -m venv venv
source venv/bin/activate

# Install dependencies
echo ""
echo "Installing dependencies..."
pip install --upgrade pip
pip install -r requirements.txt

# Create .env if it doesn't exist
if [ ! -f .env ]; then
    echo ""
    echo "Creating .env from template..."
    cp .env.example .env
    echo "IMPORTANT: Edit .env with your API keys before running the bot!"
fi

echo ""
echo "======================================"
echo "  Setup Complete!"
echo "======================================"
echo ""
echo "Next steps:"
echo "1. Edit .env with your API credentials"
echo "2. Activate the virtual environment:"
echo "   source venv/bin/activate"
echo "3. Run in simulation mode:"
echo "   cd src && python -m bot.main --simulate"
echo ""
