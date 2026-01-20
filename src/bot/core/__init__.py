"""Core trading logic modules."""

from bot.core.news_fetcher import NewsFetcher
from bot.core.market_matcher import MarketMatcher
from bot.core.ai_decider import AIDecider
from bot.core.trader import Trader
from bot.core.arbitrage import (
    ArbitrageScanner,
    ArbitrageExecutor,
    ArbitrageBot,
    ArbitrageOpportunity,
    ArbitragePosition,
)
from bot.core.capital_manager import CapitalManager
from bot.core.health_manager import HealthManager, APIStatus, APIHealthRecord
from bot.core.state_machine import StateMachine, BotState as StateMachineBotState
from bot.core.exit_engine import (
    ExitEngine,
    ExitDecision,
    ExitReason,
    ExitTargets,
    ExitEvaluation,
    PositionContext,
)
from bot.core.position_monitor import (
    PositionMonitor,
    PositionStats,
    MonitoringCycleResult,
    TradeRecord,
)
from bot.core.resilience_manager import (
    ResilienceManager,
    ResilienceAction,
    ReconnectionState,
    PauseState,
)
from bot.core.audit_trail import (
    AuditTrail,
    AuditEvent,
    AuditEventType,
    AuditSeverity,
)
from bot.core.risk_enforcer import (
    RiskEnforcer,
    RiskCheckResult,
    RiskViolationType,
)

__all__ = [
    "NewsFetcher",
    "MarketMatcher",
    "AIDecider",
    "Trader",
    "ArbitrageScanner",
    "ArbitrageExecutor",
    "ArbitrageBot",
    "ArbitrageOpportunity",
    "ArbitragePosition",
    "CapitalManager",
    "HealthManager",
    "APIStatus",
    "APIHealthRecord",
    "StateMachine",
    "StateMachineBotState",
    "ExitEngine",
    "ExitDecision",
    "ExitReason",
    "ExitTargets",
    "ExitEvaluation",
    "PositionContext",
    "PositionMonitor",
    "PositionStats",
    "MonitoringCycleResult",
    "TradeRecord",
    "ResilienceManager",
    "ResilienceAction",
    "ReconnectionState",
    "PauseState",
    "AuditTrail",
    "AuditEvent",
    "AuditEventType",
    "AuditSeverity",
    "RiskEnforcer",
    "RiskCheckResult",
    "RiskViolationType",
]
