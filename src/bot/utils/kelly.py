"""Kelly criterion position sizing."""

from __future__ import annotations


def kelly_fraction(
    probability: float,
    odds: float,
    fraction_multiplier: float = 1.0,
) -> float:
    """Calculate Kelly criterion fraction for position sizing.

    The Kelly criterion determines optimal bet size to maximize long-term growth.

    Formula: f = (p * b - (1 - p)) / b
    Where:
        f = fraction of bankroll to bet
        p = probability of winning
        b = odds received on the bet (net odds, e.g., 2.0 for even money)

    Args:
        probability: Estimated probability of winning (0.0 - 1.0).
        odds: Net odds received (payout / stake). E.g., 2.0 means 2:1.
        fraction_multiplier: Multiplier for fractional Kelly (default 1.0).
            Use < 1.0 for more conservative sizing.

    Returns:
        Suggested fraction of bankroll to bet (0.0 - 1.0).
        Returns 0.0 if bet has negative expected value.

    Example:
        >>> kelly_fraction(0.6, 2.0)  # 60% win prob, 2:1 odds
        0.2  # Bet 20% of bankroll
    """
    if probability <= 0 or probability >= 1:
        return 0.0
    if odds <= 0:
        return 0.0

    # Kelly formula
    q = 1 - probability
    f = (probability * odds - q) / odds

    # Negative EV = don't bet
    if f <= 0:
        return 0.0

    # Apply fractional multiplier and cap at 1.0
    return min(f * fraction_multiplier, 1.0)


def kelly_from_market_price(
    estimated_prob: float,
    market_price: float,
    fraction_multiplier: float = 1.0,
) -> float:
    """Calculate Kelly fraction from market price.

    Converts Polymarket-style prices (0.0 - 1.0) to odds and calculates Kelly.

    Args:
        estimated_prob: Your estimated probability of YES outcome.
        market_price: Current market price for YES (0.0 - 1.0).
        fraction_multiplier: Kelly fraction multiplier.

    Returns:
        Suggested fraction of bankroll to bet.
    """
    if market_price <= 0 or market_price >= 1:
        return 0.0

    # Convert price to odds: if price is 0.4, you get 1/0.4 = 2.5 on a win
    odds = 1.0 / market_price

    return kelly_fraction(estimated_prob, odds, fraction_multiplier)
