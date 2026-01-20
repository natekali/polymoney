"""Application settings using Pydantic."""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Bot configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=[".env", "../.env", "../../.env"],
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        validate_assignment=True,  # Allow field assignment after creation
    )

    # API Keys
    polygon_private_key: SecretStr = Field(..., description="Polygon wallet private key")
    deepseek_api_key: SecretStr = Field(..., description="DeepSeek API key")
    news_api_key: SecretStr = Field(..., description="NewsAPI key")
    gnews_api_key: SecretStr | None = Field(None, description="GNews.io API key")
    newsdata_api_key: SecretStr | None = Field(None, description="NewsData.io API key")
    polygonio_api_key: SecretStr | None = Field(None, description="Polygon.io API key")

    # Additional News API Keys (for better coverage)
    currents_api_key: SecretStr | None = Field(None, description="Currents API key (currentsapi.services)")
    thenewsapi_key: SecretStr | None = Field(None, description="TheNewsAPI key (thenewsapi.com)")
    mediastack_api_key: SecretStr | None = Field(None, description="MediaStack API key")
    worldnewsapi_key: SecretStr | None = Field(None, description="WorldNewsAPI key")

    # Polymarket Embedded Wallet Settings (for Google OAuth / Privy users)
    polymarket_funder_address: str | None = Field(
        None, description="Funder address (Polymarket proxy contract) for embedded wallets"
    )
    clob_signature_type: int = Field(
        0, ge=0, le=2,
        description="Signature type: 0=EOA, 1=Email/Magic, 2=Browser proxy"
    )

    # Telegram notifications (optional)
    telegram_bot_token: str | None = Field(None, description="Telegram bot token")
    telegram_chat_id: str | None = Field(None, description="Telegram chat ID for alerts")

    # Trading parameters
    max_position_pct: float = Field(0.20, ge=0.01, le=0.50, description="Max position size %")
    max_exposure_pct: float = Field(0.70, ge=0.10, le=1.0, description="Max total exposure %")
    min_liquidity_usd: float = Field(5000.0, ge=100.0, description="Min market liquidity")
    min_confidence: float = Field(0.70, ge=0.5, le=1.0, description="Min AI confidence to trade")
    kelly_fraction: float = Field(1.0, ge=0.1, le=2.0, description="Kelly multiplier")
    min_edge_pct: float = Field(0.05, ge=0.01, le=0.30, description="Min edge to trade")

    # Risk management
    drawdown_pause_pct: float = Field(0.40, ge=0.10, le=0.80, description="Pause at drawdown %")
    max_daily_trades: int = Field(20, ge=1, le=100, description="Max trades per day")
    max_trades_per_market: int = Field(3, ge=1, le=10, description="Max trades per market")

    # Matching
    similarity_threshold: float = Field(
        0.45, ge=0.2, le=0.9, description="Min similarity for matching"
    )

    # Polling
    poll_interval_ms: int = Field(500, ge=100, le=10000, description="Main loop poll interval")
    news_check_interval_s: int = Field(30, ge=10, le=300, description="News check interval seconds")

    # Redis
    redis_url: str = Field("redis://localhost:6379/0", description="Redis connection URL")

    # DeepSeek
    deepseek_model: str = Field("deepseek-chat", description="DeepSeek model name")
    deepseek_base_url: str = Field(
        "https://api.deepseek.com/v1", description="DeepSeek API base URL"
    )

    # Simulation
    simulate: bool = Field(True, description="Run in simulation mode (default: True for safety)")
    initial_bankroll: float = Field(1000.0, ge=10.0, description="Starting bankroll USD")

    # Performance
    use_embeddings: bool = Field(True, description="Use semantic similarity matching")
    log_level: str = Field("INFO", description="Logging level")

    # Arbitrage Settings (FAST CAPITAL ROTATION - highest priority)
    arb_enabled: bool = Field(True, description="Enable arbitrage strategy")
    arb_min_spread: float = Field(
        0.005, ge=0.001, le=0.10, description="Min spread to trade (0.5 cent = 0.005)"
    )
    arb_max_spread: float = Field(0.10, ge=0.01, le=0.25, description="Max spread (allow more opportunities)")
    arb_scan_interval_ms: int = Field(1000, ge=500, le=10000, description="Scan interval in ms (fast)")
    arb_min_liquidity: float = Field(500.0, ge=100.0, description="Min liquidity for arb markets (relaxed)")
    arb_max_position: float = Field(
        100.0, ge=10.0, le=10000.0, description="Max position per arb trade (30% of bankroll)"
    )
    arb_slippage: float = Field(0.005, ge=0.001, le=0.02, description="Slippage tolerance")
    # Extended filters for more opportunities
    arb_max_window_minutes: int = Field(60, ge=15, le=240, description="Max window length in minutes (not just 15)")
    arb_include_all_binary: bool = Field(True, description="Include all binary markets, not just crypto assets")

    # Advanced Strategy Settings
    # Spread Farming
    spread_min_pct: float = Field(0.01, ge=0.005, le=0.05, description="Min spread for farming")
    spread_max_pct: float = Field(0.05, ge=0.01, le=0.10, description="Max spread for farming")
    spread_position_size: float = Field(25.0, ge=5.0, le=100.0, description="Position size for spread")

    # Market Making
    mm_target_spread: float = Field(0.02, ge=0.01, le=0.10, description="Target spread for MM")
    mm_quote_size: float = Field(20.0, ge=5.0, le=100.0, description="Quote size for MM")
    mm_max_inventory: float = Field(25.0, ge=10.0, le=1000.0, description="Max inventory for MM")

    # Resolution Farming
    resolution_min_price: float = Field(0.95, ge=0.90, le=0.99, description="Min price for resolution")
    resolution_max_price: float = Field(0.99, ge=0.95, le=1.0, description="Max price for resolution")
    resolution_position_size: float = Field(10.0, ge=5.0, le=200.0, description="Position size")

    # Whale Copy Trading
    whale_min_winrate: float = Field(0.60, ge=0.50, le=0.90, description="Min whale win rate")
    whale_copy_ratio: float = Field(0.10, ge=0.01, le=0.50, description="Copy ratio of whale size")
    whale_max_copy_size: float = Field(8.0, ge=5.0, le=200.0, description="Max copy size")

    # Multi-Market Arbitrage
    multi_arb_min_divergence: float = Field(0.05, ge=0.02, le=0.20, description="Min divergence")
    multi_arb_max_divergence: float = Field(0.30, ge=0.10, le=0.50, description="Max divergence")
    multi_arb_position_size: float = Field(8.0, ge=5.0, le=200.0, description="Position size")

    # Dip Buying
    dip_min_pct: float = Field(0.15, ge=0.05, le=0.50, description="Min dip percentage")
    dip_max_entry_price: float = Field(0.35, ge=0.10, le=0.50, description="Max entry price")
    dip_position_size: float = Field(5.0, ge=2.0, le=100.0, description="Position size for dips")

    # Fast Capital Rotation Settings
    max_market_hours: float = Field(
        72.0, ge=1.0, le=720.0,
        description="Max hours until market resolution (skip longer markets)"
    )
    short_term_boost: float = Field(
        0.15, ge=0.0, le=0.30,
        description="Similarity score boost for short-term markets"
    )
    adaptive_rebalance: bool = Field(
        True, description="Enable adaptive strategy rebalancing based on win rates"
    )
    rebalance_interval_hours: float = Field(
        2.0, ge=0.5, le=24.0,
        description="Hours between strategy rebalancing checks"
    )
    min_trades_for_rebalance: int = Field(
        15, ge=5, le=50,
        description="Min trades before a strategy can be rebalanced"
    )
    disable_winrate_threshold: float = Field(
        0.30, ge=0.10, le=0.50,
        description="Disable strategies with win rate below this (after min trades)"
    )
