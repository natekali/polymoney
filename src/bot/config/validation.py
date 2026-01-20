"""Configuration validation utilities.

Implements Epic 1: System Foundation & Reliability
- Story 1.5: Configuration Validation on Startup
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import structlog
from pydantic import ValidationError

logger = structlog.get_logger()


@dataclass
class ValidationResult:
    """Result of configuration validation."""

    valid: bool = True
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)

    def add_error(self, message: str) -> None:
        """Add an error message."""
        self.errors.append(message)
        self.valid = False

    def add_warning(self, message: str) -> None:
        """Add a warning message."""
        self.warnings.append(message)

    def add_info(self, message: str) -> None:
        """Add an info message."""
        self.info.append(message)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "valid": self.valid,
            "errors": self.errors,
            "warnings": self.warnings,
            "info": self.info,
        }


def validate_config(settings: Any) -> ValidationResult:
    """Validate configuration at startup.

    Performs comprehensive validation including:
    - Required API keys presence
    - Value range checks
    - Consistency checks between related settings
    - Environment-specific validations

    Args:
        settings: Settings instance to validate

    Returns:
        ValidationResult with any issues found
    """
    result = ValidationResult()

    # Check required API keys
    _validate_api_keys(settings, result)

    # Check trading parameters consistency
    _validate_trading_params(settings, result)

    # Check risk management settings
    _validate_risk_params(settings, result)

    # Check arbitrage settings
    _validate_arbitrage_params(settings, result)

    # Check Telegram configuration
    _validate_telegram(settings, result)

    # Check environment-specific settings
    _validate_environment(settings, result)

    # Log summary
    if result.valid:
        logger.info(
            "Configuration validated successfully",
            warnings=len(result.warnings),
            info=len(result.info),
        )
    else:
        logger.error(
            "Configuration validation failed",
            errors=len(result.errors),
            warnings=len(result.warnings),
        )

    return result


def _validate_api_keys(settings: Any, result: ValidationResult) -> None:
    """Validate API key configuration."""
    # Required keys
    if not settings.polygon_private_key or not settings.polygon_private_key.get_secret_value():
        result.add_error("POLYGON_PRIVATE_KEY is required but not set")

    if not settings.deepseek_api_key or not settings.deepseek_api_key.get_secret_value():
        result.add_error("DEEPSEEK_API_KEY is required but not set")

    if not settings.news_api_key or not settings.news_api_key.get_secret_value():
        result.add_error("NEWS_API_KEY is required but not set")

    # Count available news sources
    news_sources = 0
    if settings.news_api_key and settings.news_api_key.get_secret_value():
        news_sources += 1
    if settings.gnews_api_key and settings.gnews_api_key.get_secret_value():
        news_sources += 1
    if settings.newsdata_api_key and settings.newsdata_api_key.get_secret_value():
        news_sources += 1
    if settings.currents_api_key and settings.currents_api_key.get_secret_value():
        news_sources += 1
    if settings.thenewsapi_key and settings.thenewsapi_key.get_secret_value():
        news_sources += 1
    if settings.mediastack_api_key and settings.mediastack_api_key.get_secret_value():
        news_sources += 1
    if settings.worldnewsapi_key and settings.worldnewsapi_key.get_secret_value():
        news_sources += 1

    if news_sources == 1:
        result.add_warning(
            "Only 1 news source configured. Consider adding backup sources for better coverage."
        )
    elif news_sources > 1:
        result.add_info(f"{news_sources} news sources configured for redundancy")


def _validate_trading_params(settings: Any, result: ValidationResult) -> None:
    """Validate trading parameter consistency."""
    # Position size vs exposure
    if settings.max_position_pct > settings.max_exposure_pct:
        result.add_error(
            f"max_position_pct ({settings.max_position_pct}) cannot exceed "
            f"max_exposure_pct ({settings.max_exposure_pct})"
        )

    # Bankroll and position sizing
    if settings.initial_bankroll < 10.0:
        result.add_error(
            f"initial_bankroll (${settings.initial_bankroll}) is below minimum $10"
        )
    elif settings.initial_bankroll < 50.0:
        result.add_warning(
            f"initial_bankroll (${settings.initial_bankroll}) is very low. "
            "Position sizes may be too small for effective trading."
        )

    # Confidence threshold
    if settings.min_confidence < 0.60:
        result.add_warning(
            f"min_confidence ({settings.min_confidence}) is low. "
            "Consider raising to 0.70 for better trade quality."
        )

    # Edge requirements
    if settings.min_edge_pct > 0.20:
        result.add_warning(
            f"min_edge_pct ({settings.min_edge_pct}) is very high. "
            "This may result in very few trading opportunities."
        )


def _validate_risk_params(settings: Any, result: ValidationResult) -> None:
    """Validate risk management parameters."""
    # Drawdown pause threshold
    if settings.drawdown_pause_pct > 0.50:
        result.add_warning(
            f"drawdown_pause_pct ({settings.drawdown_pause_pct}) is very high. "
            "Consider lowering to protect capital."
        )

    # Daily trade limits
    if settings.max_daily_trades > 50:
        result.add_warning(
            f"max_daily_trades ({settings.max_daily_trades}) is very high. "
            "This may lead to overtrading."
        )

    # Per-market limits
    if settings.max_trades_per_market > 5:
        result.add_warning(
            f"max_trades_per_market ({settings.max_trades_per_market}) is high. "
            "Consider limiting exposure per market."
        )


def _validate_arbitrage_params(settings: Any, result: ValidationResult) -> None:
    """Validate arbitrage configuration."""
    if not settings.arb_enabled:
        result.add_info("Arbitrage strategy is disabled")
        return

    # Spread range
    if settings.arb_min_spread >= settings.arb_max_spread:
        result.add_error(
            f"arb_min_spread ({settings.arb_min_spread}) must be less than "
            f"arb_max_spread ({settings.arb_max_spread})"
        )

    # Position size vs bankroll
    arb_pct_of_bankroll = settings.arb_max_position / settings.initial_bankroll
    if arb_pct_of_bankroll > 0.50:
        result.add_warning(
            f"arb_max_position (${settings.arb_max_position}) is "
            f"{arb_pct_of_bankroll:.0%} of bankroll. "
            "Consider reducing for better risk distribution."
        )

    # Scan interval
    if settings.arb_scan_interval_ms < 1000:
        result.add_warning(
            f"arb_scan_interval_ms ({settings.arb_scan_interval_ms}) is very fast. "
            "This may hit rate limits."
        )


def _validate_telegram(settings: Any, result: ValidationResult) -> None:
    """Validate Telegram configuration."""
    has_token = settings.telegram_bot_token is not None
    has_chat_id = settings.telegram_chat_id is not None

    if has_token and not has_chat_id:
        result.add_error(
            "TELEGRAM_BOT_TOKEN is set but TELEGRAM_CHAT_ID is missing"
        )
    elif has_chat_id and not has_token:
        result.add_error(
            "TELEGRAM_CHAT_ID is set but TELEGRAM_BOT_TOKEN is missing"
        )
    elif not has_token and not has_chat_id:
        result.add_info(
            "Telegram notifications not configured. "
            "Consider enabling for monitoring and control."
        )
    else:
        result.add_info("Telegram notifications configured")


def _validate_environment(settings: Any, result: ValidationResult) -> None:
    """Validate environment-specific settings."""
    # Simulation mode check
    if not settings.simulate:
        result.add_warning(
            "LIVE TRADING MODE ENABLED. Real money will be used!"
        )

    # Check if running in production environment
    env = os.getenv("ENVIRONMENT", "development").lower()
    if env in ("production", "prod") and settings.simulate:
        result.add_warning(
            "Running in production environment with simulate=True. "
            "This may be unintentional."
        )

    # Redis availability
    if "localhost" in settings.redis_url:
        result.add_info(
            "Redis configured for localhost. "
            "Ensure Redis is running for state persistence."
        )


def validate_startup(settings: Any) -> bool:
    """Validate configuration and fail fast if invalid.

    Args:
        settings: Settings instance to validate

    Returns:
        True if valid, raises SystemExit if invalid
    """
    result = validate_config(settings)

    # Log all messages
    for msg in result.info:
        logger.info(f"Config: {msg}")
    for msg in result.warnings:
        logger.warning(f"Config: {msg}")
    for msg in result.errors:
        logger.error(f"Config: {msg}")

    if not result.valid:
        logger.error(
            "Configuration validation failed. Fix errors before starting.",
            error_count=len(result.errors),
        )
        raise SystemExit(1)

    return True


def get_config_summary(settings: Any) -> dict[str, Any]:
    """Get a summary of current configuration for logging.

    Args:
        settings: Settings instance

    Returns:
        Dict with configuration summary (no secrets)
    """
    return {
        "mode": "SIMULATION" if settings.simulate else "LIVE",
        "bankroll": f"${settings.initial_bankroll:.2f}",
        "max_position_pct": f"{settings.max_position_pct:.0%}",
        "max_exposure_pct": f"{settings.max_exposure_pct:.0%}",
        "min_confidence": settings.min_confidence,
        "min_edge_pct": f"{settings.min_edge_pct:.0%}",
        "drawdown_pause_pct": f"{settings.drawdown_pause_pct:.0%}",
        "arb_enabled": settings.arb_enabled,
        "arb_max_position": f"${settings.arb_max_position:.2f}" if settings.arb_enabled else "N/A",
        "telegram_enabled": settings.telegram_bot_token is not None,
        "redis_url": settings.redis_url.split("@")[-1] if "@" in settings.redis_url else settings.redis_url,
    }
