"""Trading strategies module.

Contains various profit-generating strategies:
- Single-Market Arbitrage: Buy YES+NO when combined < $1
- Multi-Market Arbitrage: Exploit correlated market divergences
- Micro-Spread Farming: Rapid small-spread trades
- Market Making: Provide liquidity and capture spreads
- Resolution Farming: Buy near-resolved markets at 97-99%
- Whale Copy Trading: Mirror successful traders
- Dip Buying: Capitalize on price drops
- AI Probability Modeling: ML-based edge detection
"""

from bot.strategies.base import BaseStrategy, StrategyConfig, StrategyResult
from bot.strategies.spread_farming import SpreadFarmingStrategy
from bot.strategies.market_making import MarketMakingStrategy
from bot.strategies.resolution_farming import ResolutionFarmingStrategy
from bot.strategies.whale_copy import WhaleCopyStrategy
from bot.strategies.multi_arb import MultiMarketArbStrategy
from bot.strategies.dip_buying import DipBuyingStrategy
from bot.strategies.manager import StrategyManager, StrategyAllocation
from bot.strategies.selector import StrategySelector, StrategyScore

__all__ = [
    "BaseStrategy",
    "StrategyConfig",
    "StrategyResult",
    "StrategyAllocation",
    "SpreadFarmingStrategy",
    "MarketMakingStrategy",
    "ResolutionFarmingStrategy",
    "WhaleCopyStrategy",
    "MultiMarketArbStrategy",
    "DipBuyingStrategy",
    "StrategyManager",
    "StrategySelector",
    "StrategyScore",
]
