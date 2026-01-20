#!/usr/bin/env python3
"""Test script to verify bot startup and shutdown."""

import asyncio
import signal
import sys

from bot.config import Settings
from bot.main import TradingBot


async def test_bot():
    """Test bot startup and shutdown."""
    print("=" * 60)
    print("TESTING POLYMARKET BOT")
    print("=" * 60)

    # Load settings
    print("\n[1/5] Loading settings...")
    settings = Settings()
    mode = "SIMULATION" if settings.simulate else "LIVE"
    print(f"> Settings loaded (mode: {mode})")

    # Create bot
    print("\n[2/5] Creating bot instance...")
    bot = TradingBot(settings, arb_only=True)
    print("> Bot created")

    # Setup signal handlers
    print("\n[3/5] Setting up signal handlers...")

    def handler(signum, frame):
        print(f"\n! Received signal {signum}, shutting down...")
        bot.request_shutdown()

    signal.signal(signal.SIGINT, handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, handler)
    print("> Signal handlers installed")

    # Start bot
    print("\n[4/5] Starting bot (15 second test)...")
    print("   Bot will run for 15 seconds, then auto-shutdown")
    print("   Press Ctrl+C to stop early\n")

    # Create a task that will shut down after 15 seconds
    async def auto_shutdown():
        await asyncio.sleep(15)
        print("\n! Auto-shutdown timeout reached")
        bot.request_shutdown()

    shutdown_task = asyncio.create_task(auto_shutdown())

    # Start bot
    try:
        await bot.start()
    except Exception as e:
        print(f"\n! Bot error: {e}")
        import traceback

        traceback.print_exc()

    # Cancel shutdown task if still running
    if not shutdown_task.done():
        shutdown_task.cancel()
        try:
            await shutdown_task
        except asyncio.CancelledError:
            pass

    print("\n[5/5] Shutdown complete")
    print("=" * 60)
    print("BOT TEST COMPLETED")
    print("=" * 60)

    # Test Telegram manager if available
    if bot.telegram_manager:
        print("\n> Telegram manager was active:")
        info = bot.telegram_manager.get_info()
        print(f"  - State: {info.state.value}")
        print(f"  - Mode: {info.mode}")
        print(f"  - Strategy: {info.strategy}")
        print(f"  - Actions tracked:")
        print(f"    * Arbitrage scans: {info.actions.arbitrage_scans}")
        print(f"    * Opportunities found: {info.actions.arbitrage_opportunities}")
    else:
        print("\n> Telegram manager was not active")

    return True


if __name__ == "__main__":
    try:
        result = asyncio.run(test_bot())
        sys.exit(0 if result else 1)
    except KeyboardInterrupt:
        print("\n\n> Test interrupted by user")
        sys.exit(1)
    except Exception as e:
        print(f"\n\n> Test failed: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)
