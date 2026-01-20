"""Tests for configuration validation."""

from unittest.mock import MagicMock

import pytest

from bot.config.validation import (
    validate_config,
    validate_startup,
    get_config_summary,
    ValidationResult,
)


class MockSecretStr:
    """Mock for SecretStr that supports get_secret_value."""

    def __init__(self, value: str):
        self._value = value

    def get_secret_value(self) -> str:
        return self._value


class MockSettings:
    """Mock settings class with actual attribute values."""

    def __init__(self):
        self.simulate = True
        self.initial_bankroll = 1000.0
        self.max_position_pct = 0.20
        self.max_exposure_pct = 0.70
        self.min_confidence = 0.70
        self.min_edge_pct = 0.05
        self.drawdown_pause_pct = 0.40
        self.max_daily_trades = 20
        self.max_trades_per_market = 3
        self.arb_enabled = True
        self.arb_min_spread = 0.01
        self.arb_max_spread = 0.05
        self.arb_max_position = 100.0
        self.arb_scan_interval_ms = 2000
        self.telegram_bot_token = None
        self.telegram_chat_id = None
        self.redis_url = "redis://localhost:6379/0"

        # API keys
        self.polygon_private_key = MockSecretStr("0x" + "a" * 64)
        self.deepseek_api_key = MockSecretStr("test-key")
        self.news_api_key = MockSecretStr("test-key")
        self.gnews_api_key = None
        self.newsdata_api_key = None
        self.currents_api_key = None
        self.thenewsapi_key = None
        self.mediastack_api_key = None
        self.worldnewsapi_key = None


@pytest.fixture
def valid_settings():
    """Create valid mock settings."""
    return MockSettings()


class TestValidationResult:
    """Tests for ValidationResult dataclass."""

    def test_default_valid(self):
        """Test result is valid by default."""
        result = ValidationResult()
        assert result.valid is True
        assert len(result.errors) == 0

    def test_add_error_invalidates(self):
        """Test adding error invalidates result."""
        result = ValidationResult()
        result.add_error("Test error")

        assert result.valid is False
        assert "Test error" in result.errors

    def test_add_warning_keeps_valid(self):
        """Test adding warning keeps result valid."""
        result = ValidationResult()
        result.add_warning("Test warning")

        assert result.valid is True
        assert "Test warning" in result.warnings

    def test_add_info(self):
        """Test adding info message."""
        result = ValidationResult()
        result.add_info("Test info")

        assert "Test info" in result.info

    def test_to_dict(self):
        """Test serialization to dictionary."""
        result = ValidationResult()
        result.add_error("Error 1")
        result.add_warning("Warning 1")
        result.add_info("Info 1")

        data = result.to_dict()

        assert data["valid"] is False
        assert "Error 1" in data["errors"]
        assert "Warning 1" in data["warnings"]
        assert "Info 1" in data["info"]


class TestValidateConfig:
    """Tests for validate_config function."""

    def test_valid_config(self, valid_settings):
        """Test validation passes for valid config."""
        result = validate_config(valid_settings)
        assert result.valid is True

    def test_missing_polygon_key(self, valid_settings):
        """Test error on missing Polygon key."""
        valid_settings.polygon_private_key = MockSecretStr("")

        result = validate_config(valid_settings)

        assert result.valid is False
        assert any("POLYGON_PRIVATE_KEY" in e for e in result.errors)

    def test_missing_deepseek_key(self, valid_settings):
        """Test error on missing DeepSeek key."""
        valid_settings.deepseek_api_key = MockSecretStr("")

        result = validate_config(valid_settings)

        assert result.valid is False
        assert any("DEEPSEEK_API_KEY" in e for e in result.errors)

    def test_missing_news_key(self, valid_settings):
        """Test error on missing News API key."""
        valid_settings.news_api_key = MockSecretStr("")

        result = validate_config(valid_settings)

        assert result.valid is False
        assert any("NEWS_API_KEY" in e for e in result.errors)

    def test_warning_single_news_source(self, valid_settings):
        """Test warning when only one news source."""
        result = validate_config(valid_settings)

        assert any("1 news source" in w for w in result.warnings)

    def test_info_multiple_news_sources(self, valid_settings):
        """Test info message with multiple news sources."""
        valid_settings.gnews_api_key = MockSecretStr("key")

        result = validate_config(valid_settings)

        assert any("2 news sources" in i for i in result.info)

    def test_position_exceeds_exposure(self, valid_settings):
        """Test error when position > exposure."""
        valid_settings.max_position_pct = 0.80
        valid_settings.max_exposure_pct = 0.70

        result = validate_config(valid_settings)

        assert result.valid is False
        assert any("max_position_pct" in e for e in result.errors)

    def test_low_bankroll_error(self, valid_settings):
        """Test error on too low bankroll."""
        valid_settings.initial_bankroll = 5.0

        result = validate_config(valid_settings)

        assert result.valid is False
        assert any("initial_bankroll" in e for e in result.errors)

    def test_low_bankroll_warning(self, valid_settings):
        """Test warning on low bankroll."""
        valid_settings.initial_bankroll = 30.0

        result = validate_config(valid_settings)

        assert any("initial_bankroll" in w for w in result.warnings)

    def test_low_confidence_warning(self, valid_settings):
        """Test warning on low confidence threshold."""
        valid_settings.min_confidence = 0.55

        result = validate_config(valid_settings)

        assert any("min_confidence" in w for w in result.warnings)

    def test_high_edge_warning(self, valid_settings):
        """Test warning on very high edge requirement."""
        valid_settings.min_edge_pct = 0.25

        result = validate_config(valid_settings)

        assert any("min_edge_pct" in w for w in result.warnings)

    def test_high_drawdown_warning(self, valid_settings):
        """Test warning on high drawdown threshold."""
        valid_settings.drawdown_pause_pct = 0.60

        result = validate_config(valid_settings)

        assert any("drawdown_pause_pct" in w for w in result.warnings)

    def test_high_daily_trades_warning(self, valid_settings):
        """Test warning on high daily trade limit."""
        valid_settings.max_daily_trades = 60

        result = validate_config(valid_settings)

        assert any("max_daily_trades" in w for w in result.warnings)

    def test_arb_spread_range_error(self, valid_settings):
        """Test error when arb min >= max spread."""
        valid_settings.arb_min_spread = 0.05
        valid_settings.arb_max_spread = 0.03

        result = validate_config(valid_settings)

        assert result.valid is False
        assert any("arb_min_spread" in e for e in result.errors)

    def test_arb_high_position_warning(self, valid_settings):
        """Test warning on high arb position size."""
        valid_settings.arb_max_position = 600.0  # 60% of $1000

        result = validate_config(valid_settings)

        assert any("arb_max_position" in w for w in result.warnings)

    def test_telegram_token_without_chat_id(self, valid_settings):
        """Test error when token set but no chat ID."""
        valid_settings.telegram_bot_token = "test-token"
        valid_settings.telegram_chat_id = None

        result = validate_config(valid_settings)

        assert result.valid is False
        assert any("TELEGRAM_CHAT_ID" in e for e in result.errors)

    def test_telegram_chat_id_without_token(self, valid_settings):
        """Test error when chat ID set but no token."""
        valid_settings.telegram_bot_token = None
        valid_settings.telegram_chat_id = "12345"

        result = validate_config(valid_settings)

        assert result.valid is False
        assert any("TELEGRAM_BOT_TOKEN" in e for e in result.errors)

    def test_telegram_not_configured_info(self, valid_settings):
        """Test info message when Telegram not configured."""
        result = validate_config(valid_settings)

        assert any("Telegram notifications not configured" in i for i in result.info)

    def test_live_mode_warning(self, valid_settings):
        """Test warning when live mode enabled."""
        valid_settings.simulate = False

        result = validate_config(valid_settings)

        assert any("LIVE TRADING" in w for w in result.warnings)

    def test_arb_disabled_info(self, valid_settings):
        """Test info message when arb disabled."""
        valid_settings.arb_enabled = False

        result = validate_config(valid_settings)

        assert any("Arbitrage strategy is disabled" in i for i in result.info)


class TestValidateStartup:
    """Tests for validate_startup function."""

    def test_valid_config_returns_true(self, valid_settings):
        """Test returns True for valid config."""
        result = validate_startup(valid_settings)
        assert result is True

    def test_invalid_config_raises(self, valid_settings):
        """Test raises SystemExit for invalid config."""
        valid_settings.polygon_private_key = MockSecretStr("")

        with pytest.raises(SystemExit):
            validate_startup(valid_settings)


class TestGetConfigSummary:
    """Tests for get_config_summary function."""

    def test_returns_summary(self, valid_settings):
        """Test returns configuration summary."""
        summary = get_config_summary(valid_settings)

        assert summary["mode"] == "SIMULATION"
        assert "$1000.00" in summary["bankroll"]
        assert "20%" in summary["max_position_pct"]
        assert "70%" in summary["max_exposure_pct"]
        assert summary["arb_enabled"] is True
        assert summary["telegram_enabled"] is False

    def test_live_mode_summary(self, valid_settings):
        """Test summary shows LIVE mode."""
        valid_settings.simulate = False

        summary = get_config_summary(valid_settings)

        assert summary["mode"] == "LIVE"

    def test_telegram_enabled_summary(self, valid_settings):
        """Test summary shows Telegram enabled."""
        valid_settings.telegram_bot_token = "test-token"
        valid_settings.telegram_chat_id = "12345"

        summary = get_config_summary(valid_settings)

        assert summary["telegram_enabled"] is True
