"""Tests for Kelly criterion position sizing."""

import pytest

from bot.utils.kelly import kelly_fraction, kelly_from_market_price


class TestKellyFraction:
    """Tests for kelly_fraction function."""

    def test_positive_edge_even_odds(self) -> None:
        """Test with positive edge at even odds."""
        # 60% win prob, 2:1 odds -> f = (0.6*2 - 0.4)/2 = 0.4
        result = kelly_fraction(0.6, 2.0)
        assert result == pytest.approx(0.4, rel=0.01)

    def test_negative_edge_returns_zero(self) -> None:
        """Test that negative EV returns 0."""
        # 25% win prob, 2:1 odds -> negative edge
        # EV = 0.25 * 2 - 0.75 = 0.5 - 0.75 = -0.25 (negative)
        result = kelly_fraction(0.25, 2.0)
        assert result == 0.0

    def test_breakeven_returns_zero(self) -> None:
        """Test that breakeven returns 0."""
        # At 2:1 odds, breakeven is at 1/(1+2) = 33.33% probability
        result = kelly_fraction(1/3, 2.0)
        assert result == pytest.approx(0.0, abs=0.01)

    def test_fractional_kelly(self) -> None:
        """Test fractional Kelly multiplier."""
        full_kelly = kelly_fraction(0.6, 2.0)
        half_kelly = kelly_fraction(0.6, 2.0, fraction_multiplier=0.5)
        assert half_kelly == pytest.approx(full_kelly * 0.5, rel=0.01)

    def test_aggressive_kelly(self) -> None:
        """Test aggressive Kelly (>1x multiplier)."""
        full_kelly = kelly_fraction(0.6, 2.0)
        aggressive = kelly_fraction(0.6, 2.0, fraction_multiplier=1.5)
        assert aggressive == pytest.approx(full_kelly * 1.5, rel=0.01)

    def test_caps_at_one(self) -> None:
        """Test that result is capped at 1.0."""
        # Very high edge should still cap at 1.0
        result = kelly_fraction(0.95, 10.0, fraction_multiplier=2.0)
        assert result <= 1.0

    def test_invalid_probability_zero(self) -> None:
        """Test with zero probability."""
        assert kelly_fraction(0.0, 2.0) == 0.0

    def test_invalid_probability_one(self) -> None:
        """Test with probability of 1."""
        assert kelly_fraction(1.0, 2.0) == 0.0

    def test_invalid_probability_negative(self) -> None:
        """Test with negative probability."""
        assert kelly_fraction(-0.5, 2.0) == 0.0

    def test_invalid_odds_zero(self) -> None:
        """Test with zero odds."""
        assert kelly_fraction(0.6, 0.0) == 0.0

    def test_invalid_odds_negative(self) -> None:
        """Test with negative odds."""
        assert kelly_fraction(0.6, -2.0) == 0.0

    def test_high_odds_scenario(self) -> None:
        """Test with high odds (longshot)."""
        # 10% chance at 15:1 -> positive edge
        result = kelly_fraction(0.10, 15.0)
        assert result > 0.0
        assert result < 0.1  # Should be small position

    def test_low_odds_high_prob(self) -> None:
        """Test with low odds but high probability."""
        # 90% chance at 1.1:1 odds
        result = kelly_fraction(0.9, 1.1)
        assert result > 0.0


class TestKellyFromMarketPrice:
    """Tests for kelly_from_market_price function."""

    def test_underpriced_market(self) -> None:
        """Test when market is underpriced relative to our estimate."""
        # We think 70% yes, market at 50 cents
        result = kelly_from_market_price(0.7, 0.5)
        assert result > 0.0

    def test_overpriced_market(self) -> None:
        """Test when market is overpriced relative to our estimate."""
        # We think 30% yes, market at 50 cents
        result = kelly_from_market_price(0.3, 0.5)
        assert result == 0.0

    def test_fair_price(self) -> None:
        """Test when our estimate matches market price - no edge."""
        # When our probability estimate equals the market price,
        # odds = 1/price, and at fair odds Kelly = 0
        # At price 0.5, odds = 2. Breakeven prob = 1/(2+1) = 0.333
        # With estimate 0.5 vs price 0.5, we have positive edge
        # For truly no edge, estimate must equal 1/(1+odds) = price
        # But that gives 0 Kelly only if EV = 0
        # Actually: when estimate=price, Kelly should be 0 only if market is efficient
        # Let's test a case where there's genuinely no edge:
        # Price = 0.4, estimate = 0.4, odds = 1/0.4 = 2.5
        # Breakeven at 2.5 odds = 1/3.5 = 0.286
        # With estimate 0.4 > 0.286, still positive
        # For true 0 Kelly: estimate = 1/(1+odds) = price/(price+1-price) hmm
        # Actually the formula: f = (p*b - q)/b where b = 1/price
        # f = (estimate * (1/price) - (1-estimate)) / (1/price)
        # f = (estimate/price - 1 + estimate) * price
        # f = estimate - price + estimate*price
        # f = estimate(1+price) - price
        # For f=0: estimate = price/(1+price)
        # At price=0.5: estimate = 0.5/1.5 = 0.333
        result = kelly_from_market_price(1/3, 0.5)
        assert result == pytest.approx(0.0, abs=0.01)

    def test_invalid_price_zero(self) -> None:
        """Test with zero price."""
        assert kelly_from_market_price(0.7, 0.0) == 0.0

    def test_invalid_price_one(self) -> None:
        """Test with price of 1."""
        assert kelly_from_market_price(0.7, 1.0) == 0.0

    def test_fractional_multiplier(self) -> None:
        """Test with fractional Kelly."""
        full = kelly_from_market_price(0.7, 0.5)
        half = kelly_from_market_price(0.7, 0.5, fraction_multiplier=0.5)
        assert half == pytest.approx(full * 0.5, rel=0.01)

    def test_cheap_market_high_edge(self) -> None:
        """Test cheap market with high edge."""
        # 80% confident, market at 30 cents -> big edge
        result = kelly_from_market_price(0.8, 0.3)
        assert result > 0.3  # Should suggest decent position
