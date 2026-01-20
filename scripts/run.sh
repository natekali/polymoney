#!/bin/bash
# Polymarket Bot Run Script for Linux/Mac

cd "$(dirname "$0")/.."

# Activate virtual environment if it exists
if [ -d "venv" ]; then
    source venv/bin/activate
fi

# Default to simulation mode with all strategies
MODE="${1:---simulate}"
STRATEGIES="${2:---all}"

echo "Starting Polymarket Bot..."
echo "Mode: $MODE"
echo "Strategies: $STRATEGIES"
echo ""

cd src
PYTHONPATH=. python -m bot.main $MODE $STRATEGIES
