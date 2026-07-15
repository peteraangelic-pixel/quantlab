"""Testy Areny: determinizm powtórki (kryterium Etapu 1.5) i zgodność
trybu równoległego z sekwencyjnym."""

from quantlab_research.arena import AgentSpec, run_arena
from quantlab_research.backtest import ExecParams, InstrumentSpec
from quantlab_research.strategies import random_flipper

SPEC = InstrumentSpec("TEST", contract_size=1.0, commission_per_lot_side=0.5)
E0 = ExecParams(latency_ms=0, slippage=0.0)


def make_ticks(n: int = 2_000) -> list[dict]:
    # Deterministyczny "zygzak" mid ± spread — bez modułu random.
    return [
        {
            "recv_ts_ms": i,
            "bid": 100.0 + (i % 7) * 0.01,
            "ask": 100.02 + (i % 7) * 0.01,
            "symbol": "TEST",
        }
        for i in range(n)
    ]


def agents(n: int = 100) -> list[AgentSpec]:
    return [
        AgentSpec(
            f"rand-{s}",
            random_flipper,
            {"lots": 1.0, "flip_prob": 0.01, "seed": s},
            SPEC,
            E0,
        )
        for s in range(n)
    ]


def test_replay_is_deterministic():
    # KRYTERIUM ETAPU 1.5: powtórka daje identyczny wynik co do bitu.
    ticks = make_ticks()
    first = run_arena(ticks, agents(100), processes=0)
    second = run_arena(ticks, agents(100), processes=0)
    assert first.equals(second)
    # Agenci faktycznie handlowali i różnią się między sobą.
    assert first["n_fills"].sum() > 100
    assert first["net_pnl"].n_unique() > 1


def test_parallel_matches_sequential():
    # Multiprocessing nie może zmieniać wyników — tylko czas.
    ticks = make_ticks(500)
    seq = run_arena(ticks, agents(8), processes=0)
    par = run_arena(ticks, agents(8), processes=2)
    assert seq.equals(par)
