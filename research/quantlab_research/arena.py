"""Virtual Trading Arena (Etap 1.5): N agentów na identycznym strumieniu.

Każdy agent to niezależny przebieg backtestera (backtest.run) na TYM SAMYM
strumieniu ticków — pełna porównywalność wyników. Żaden agent nie wysyła
zleceń do brokera; wszystko jest papierowe.

Równoległość: multiprocessing (agenci są w pełni niezależni). Strumień
ticków jest przekazywany do workerów raz, przy starcie puli — nie per agent.
Determinizm: strategia powstaje z (fabryka, parametry), a cała losowość
musi pochodzić z seedów w parametrach — powtórka daje identyczny wynik.

UWAGA anty-overfitting (DECISIONS.md): arena PORÓWNUJE strategie na
identycznych danych, ale jej ranking to jedna próbka — selekcja zwycięzców
zawsze przechodzi przez walk-forward i deflated Sharpe, nie przez tabelę
areny.

Użycie:
    from quantlab_research.arena import AgentSpec, run_arena
    agents = [
        AgentSpec(f"rand-{s}", random_flipper,
                  {"lots": 1.0, "flip_prob": 0.002, "seed": s}, SPECS["XAUUSD"])
        for s in range(100)
    ]
    leaderboard = run_arena(ticks, agents)
"""

from __future__ import annotations

import multiprocessing
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import polars as pl

from .backtest import ExecParams, InstrumentSpec, Strategy, run


@dataclass(frozen=True)
class AgentSpec:
    """Definicja agenta: fabryka strategii + parametry (picklowalne).

    `factory` musi być funkcją na poziomie modułu (np. strategies.random_flipper)
    — strategia-domknięcie powstaje dopiero w workerze."""

    name: str
    factory: Callable[..., Strategy]
    params: dict = field(default_factory=dict)
    instrument: InstrumentSpec = None  # type: ignore[assignment]
    exec_params: ExecParams = ExecParams()


# Strumień ticków współdzielony w obrębie workera (ustawiany raz na proces).
_TICKS: list[dict] = []


def _init_worker(ticks: list[dict]) -> None:
    global _TICKS
    _TICKS = ticks


def _run_agent(agent: AgentSpec) -> dict:
    strategy = agent.factory(**agent.params)
    result = run(_TICKS, strategy, agent.instrument, agent.exec_params)
    return {"agent": agent.name, **result.summary}


def run_arena(
    ticks: Iterable[dict],
    agents: list[AgentSpec],
    processes: int | None = None,
) -> pl.DataFrame:
    """Odtwarza strumień dla wszystkich agentów, zwraca tabelę wyników
    posortowaną po net_pnl.

    processes=None → tyle, ile rdzeni; processes=0 → sekwencyjnie
    (przydatne w testach i do debugowania).
    """
    ticks = list(ticks)
    if processes == 0:
        _init_worker(ticks)
        rows = [_run_agent(a) for a in agents]
    else:
        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool(processes, initializer=_init_worker, initargs=(ticks,)) as pool:
            rows = pool.map(_run_agent, agents)
    return pl.DataFrame(rows).sort("net_pnl", descending=True)
