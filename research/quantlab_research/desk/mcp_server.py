"""Serwer MCP (FastMCP) — „ręce" AI nad deską.

Odpowiednik narzędzi, które Grok/Codex/Claude mogą naciskać: status,
wyniki backtestu, limity, kill switch. AI może PYTAĆ i USTAWIAĆ limity,
ale NIE ma bezpośredniego „wyślij zlecenie" — to robi PaperBroker po
zatwierdzeniu RiskManagera. To celowe: model decyduje, kod egzekwuje.

Uruchomienie:
    python -m quantlab_research.desk.cli mcp
    # potem w kliencie MCP: http://localhost:8000/mcp
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from fastmcp import FastMCP

from .desk import Desk, DeskConfig
from .report import generate_html_report
from .risk import RiskLimits
from .signals import STRATEGIES
from .synthetic import generate_bars


def create_mcp(desk: "Desk | None" = None) -> FastMCP:
    if desk is None:
        # Tryb „read-only demo": desk na syntetycznych danych, bez źródła live.
        bars = generate_bars(n=600, seed=7)
        desk = Desk(
            DeskConfig(symbol="SYNTH", timeframe="1m", strategy="rsi",
                       risk=RiskLimits(max_daily_loss_pct=0.08))
        )
        desk.run(bars)

    mcp = FastMCP("quantlab-desk")

    @mcp.tool
    def desk_status() -> dict:
        """Pełny stan desku: equity, pozycje, limity, ostatnie metryki."""
        return desk.snapshot(tail=50)

    @mcp.tool
    def desk_metrics() -> dict:
        """Metryki badawcze (Sharpe, maxDD, expectancy, win rate)."""
        return desk.summary()

    @mcp.tool
    def desk_bars(limit: int = 100) -> list:
        """Ostatnie `limit` świec (ts_ms, OHLCV)."""
        return desk.bars[-limit:]

    @mcp.tool
    def desk_decisions(limit: int = 20) -> list:
        """Ostatnie decyzje z trace'em (sygnał, risk, pozycja)."""
        return desk.decisions[-limit:]

    @mcp.tool
    def desk_strategies() -> list:
        """Dostępne strategie sygnałowe."""
        return sorted(STRATEGIES)

    @mcp.tool
    def desk_backtest(strategy: str = "rsi", params_json: str = "{}",
                      n_bars: int = 800, timeframe: str = "1m",
                      seed: int = 7) -> dict:
        """Backtest strategii na DETERMINISTYCZNYCH danych syntetycznych.

        To narzędzie do sprawdzenia pipeline'u, nie do „ Udowadniania" edge'u
        na losowych danych. Wynik służy wyłącznie regresji/inspekcji.
        """
        try:
            params = json.loads(params_json) if params_json else {}
        except json.JSONDecodeError as exc:
            return {"error": f"params_json nie jest JSON: {exc}"}
        bars = generate_bars(n=n_bars, timeframe_ms=_tf_ms(timeframe), seed=seed)
        d = Desk(DeskConfig(symbol="SYNTH", timeframe=timeframe, strategy=strategy,
                            strategy_params=params))
        return d.run(bars)

    @mcp.tool
    def desk_set_risk(name: str, value: float) -> dict:
        """Ustaw limit ryzyka (max_position_units, max_daily_loss_pct, ...)."""
        try:
            return desk.set_risk(name, value)
        except ValueError as exc:
            return {"error": str(exc)}

    @mcp.tool
    def desk_kill(reason: str = "kill switch z MCP") -> dict:
        """Zatrzymaj otwieranie nowych pozycji (odwracalne)."""
        desk.kill(reason)
        return {"kill_switch": True, "reason": reason}

    @mcp.tool
    def desk_resume() -> dict:
        """Wyłącz kill switch."""
        desk.resume()
        return {"kill_switch": False}

    @mcp.tool
    def desk_report() -> str:
        """Wygeneruj raport HTML i zwróć ścieżkę pliku."""
        with tempfile.TemporaryDirectory() as td:
            p = generate_html_report(desk, Path(td) / "report.html")
            return str(p)

    @mcp.tool
    def desk_explain() -> str:
        """Co desk potrafi i czego NIE robi (czytelne dla agenta)."""
        return (
            "quantlab desk: papierowy backtest/replay na zamkniętych świecach. "
            "Przepływ: bar -> wskaźniki -> sygnał -> risk manager -> PaperBroker -> log. "
            "NIE wysyła zleceń na giełdę. Nie ma live feed bez źródła. "
            "Kill switch i limity znajdują się w RiskManager, poza zasięgiem AI."
        )

    return mcp


def _tf_ms(tf: str) -> int:
    from .bars import parse_timeframe

    return parse_timeframe(tf)
