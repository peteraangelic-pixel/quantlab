"""quantlab desk — papierowy trading/research terminal.

Moduły:
    bars        — agregacja ticków do świec OHLCV
    indicators  — TA-Lib-like wskaźniki (numpy + opcjonalny ta-lib)
    signals     — strategie sygnałowe (baseline badawczy)
    risk        — RiskManager (limity, kill switch)
    broker      — PaperBroker + CCXTMarketData + ReplayMarket
    portfolio   — metryki (QuantStats-like) + wagi (skfolio-like)
    store       — JSONL / Parquet / opcjonalny TimescaleDB
    desk        — orchestrator
    report      — self-contained raport HTML
    dashboard   — FastAPI + WebSocket terminal
    mcp_server  — FastMCP „ręce" AI
    synthetic   — deterministyczne dane demo/testowe
"""

from .bars import Bar, TIMEFRAME_MS, ticks_to_bars  # noqa: F401
from .desk import Desk, DeskConfig, periods_per_year  # noqa: F401
from .risk import RiskDecision, RiskLimits, RiskManager  # noqa: F401
from .signals import Signal, SignalContext, make_strategy  # noqa: F401
from .synthetic import generate_bars, generate_ticks  # noqa: F401

__all__ = [
    "Bar",
    "TIMEFRAME_MS",
    "Desk",
    "DeskConfig",
    "RiskDecision",
    "RiskLimits",
    "RiskManager",
    "Signal",
    "SignalContext",
    "make_strategy",
    "generate_bars",
    "generate_ticks",
    "periods_per_year",
]
