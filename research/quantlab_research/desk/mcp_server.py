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

from .approvals import ApprovalError, ApprovalGate
from .desk import Desk, DeskConfig
from .report import generate_html_report
from .risk import RiskLimits
from .signals import STRATEGIES
from .synthetic import generate_bars

MUTATING_ACTIONS = ("set_risk", "resume")


def create_mcp(desk: "Desk | None" = None,
               approval: "ApprovalGate | None" = None) -> FastMCP:
    if desk is None:
        # Tryb „read-only demo": desk na syntetycznych danych, bez źródła live.
        bars = generate_bars(n=600, seed=7)
        desk = Desk(
            DeskConfig(symbol="SYNTH", timeframe="1m", strategy="rsi",
                       risk=RiskLimits(max_daily_loss_pct=0.08))
        )
        desk.run(bars)
    if approval is None:
        approval = ApprovalGate(Path("out") / "approvals.jsonl")

    def _mutate(action: str, ticket_id: "str | None", apply: "callable", args_note: str) -> dict:
        """Wspólna ścieżka akcji mutujących: consume ticketu → wykonanie."""
        if not ticket_id:
            req = approval.request(action, reason="auto-request z MCP")
            return {
                "error": f"akcja {action!r} wymaga zatwierdzenia poza czatem "
                         "(wzorzec HyperGrok Ask-first). Ticket utworzony.",
                "ticket": req,
                "next_step": f"człowiek zatwierdza: desk_approve('{req['ticket_id']}'), "
                             f"potem powtórz z ticket_id='{req['ticket_id']}'",
                "args_note": args_note,
            }
        try:
            approval.consume(ticket_id, action)
        except ApprovalError as exc:
            return {"error": str(exc)}
        return apply()

    mcp = FastMCP("quantlab-desk")

    @mcp.tool
    def desk_request_approval(action: str, args_json: str = "{}",
                              reason: str = "") -> dict:
        """Poproś o TICKET na akcję mutującą (set_risk/resume).

        Zatwierdzenie następuje POZA czatem (human-in-the-loop); LLM może
        tylko zaproponować. Zwraca ticket_id do powtórzenia akcji.
        """
        try:
            args = json.loads(args_json) if args_json else {}
        except json.JSONDecodeError as exc:
            return {"error": f"args_json nie jest JSON: {exc}"}
        if action not in MUTATING_ACTIONS:
            return {"error": f"nieznana akcja {action!r}; dozwolone: {MUTATING_ACTIONS}"}
        return approval.request(action, args, reason=reason)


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
    def desk_set_risk(name: str, value: float, ticket_id: "str | None" = None) -> dict:
        """Ustaw limit ryzyka — WYMAGA ticket-ID (desk_request_approval)."""
        def apply():
            try:
                return desk.set_risk(name, value)
            except ValueError as exc:
                return {"error": str(exc)}
        return _mutate("set_risk", ticket_id, apply,
                       f"{{\"name\": \"{name}\", \"value\": {value}}}")

    @mcp.tool
    def desk_kill(reason: str = "kill switch z MCP") -> dict:
        """Zatrzymaj otwieranie nowych pozycji (odwracalne).

        BEZ ticketu — redukcja ryzyka nie może być zablokowana biurokracją
        (ta sama zasada co flatten na kill switchu w desk.py).
        """
        desk.kill(reason)
        return {"kill_switch": True, "reason": reason}

    @mcp.tool
    def desk_resume(ticket_id: "str | None" = None) -> dict:
        """Wyłącz kill switch — WYMAGA ticket-ID (wznowienie = zwiększa ryzyko)."""
        def apply():
            desk.resume()
            return {"kill_switch": False}
        return _mutate("resume", ticket_id, apply, "{}")

    @mcp.tool
    def desk_list_approvals() -> list:
        """Rejestr ticketów zatwierdzeń (pending/approved/used/expired)."""
        return approval.list()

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
            "Kill switch i limity znajdują się w RiskManager, poza zasięgiem AI. "
            "Akcje mutujące (set_risk, resume) wymagają TICKET-ID zatwierdzonego "
            "POZA czatem (desk_request_approval → człowiek → desk_approve → "
            "powtórz akcję z ticket_id). Kill nie wymaga ticketu (redukcja ryzyka)."
        )

    return mcp


def _tf_ms(tf: str) -> int:
    from .bars import parse_timeframe

    return parse_timeframe(tf)
