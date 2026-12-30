"""Testy strategii trail_stop i gap_fade (@evanmori) — punkt 3 z listy postów.

Determinizm: stan w domknięciu, świeża instancja na run/fold → brak
przenoszenia stanu między eksperymentami. Wyjście trailing = waga 0,
nigdy odwrócenie.
"""

from __future__ import annotations

import polars as pl
import pytest

from quantlab_research.desk.desk import Desk, DeskConfig
from quantlab_research.desk.signals import (
    SignalContext,
    gap_fade,
    make_strategy,
    trail_stop,
)
from quantlab_research.desk.synthetic import generate_bars


def _ctx(closes: "list[float]", position: float = 0.0) -> SignalContext:
    closes = [float(c) for c in closes]
    bars = pl.DataFrame({
        "ts_ms": [i * 60_000 for i in range(len(closes))],
        "open": closes, "high": closes, "low": closes, "close": closes,
        "volume": [0.0] * len(closes), "ticks": [0] * len(closes),
    })
    return SignalContext(ts_ms=(len(closes) - 1) * 60_000, symbol="T",
                         price=closes[-1], bars=bars, ind={}, position=position)


# ------------------------------------------------------------ trail_stop
def test_trail_enters_on_momentum_and_stops_out() -> None:
    strat = trail_stop(momentum_bars=3, trail_pct=0.02, weight=0.5)
    s = strat(_ctx([100, 100, 100, 100, 100, 100, 101, 102, 103, 104]))
    assert s.target_weight == 0.5 and "trail: long" in s.reason
    # kontynuacja: trzymaj
    s = strat(_ctx([100, 100, 100, 100, 100, 100, 101, 102, 103, 105], position=1.0))
    assert s.target_weight is None
    # retracement >2% od ekstremum 105 → stop (waga 0, NIE odwrócenie)
    s = strat(_ctx([100, 100, 100, 100, 100, 100, 101, 102, 103, 102.0], position=1.0))
    assert s.target_weight == 0.0 and "stop" in s.reason


def test_trail_short_symmetric() -> None:
    strat = trail_stop(momentum_bars=3, trail_pct=0.02, weight=0.5)
    s = strat(_ctx([104, 104, 104, 103, 102, 101, 100, 99, 98, 97]))
    assert s.target_weight == -0.5 and "trail: short" in s.reason


def test_trail_no_lookahead_uses_closed_bars_only() -> None:
    strat = trail_stop(momentum_bars=3, trail_pct=0.02)
    # pęd liczony z zamkniętej świecy sprzed 3 barów + bieżący close
    s = strat(_ctx([100, 100, 100, 100, 100, 100, 100, 100, 100, 100]))
    assert s.target_weight is None  # brak pędu → bez zmian


def test_trail_registered_in_make_strategy() -> None:
    strat = make_strategy("trail_stop", {"trail_pct": 0.02})
    assert callable(strat)
    strat(_ctx([100, 100, 100, 100, 100, 100, 101, 102, 103, 104]))  # tworzy stan
    assert strat._state["side"] == 1.0


# -------------------------------------------------------------- gap_fade
def test_gap_fade_fades_the_jump() -> None:
    strat = gap_fade(lookback=4, gap_pct=0.01, exit_bars=10, weight=0.35)
    # skok +2% w 4 świece → fade = short
    s = strat(_ctx([100, 100, 100, 100, 100.5, 101, 101.5, 102.0]))
    assert s.target_weight == pytest.approx(-0.35)
    assert "short" in s.reason
    # kolejna świeca: trzymaj (gap nadal otwarty)
    s = strat(_ctx([100, 100, 100, 100, 100.5, 101, 101.5, 102.0, 102.1]))
    assert s.target_weight is None


def test_gap_fade_exits_when_gap_closed() -> None:
    strat = gap_fade(lookback=4, gap_pct=0.01, exit_bars=10, weight=0.35)
    strat(_ctx([100, 100, 100, 100, 100.5, 101, 101.5, 102.0]))  # wejście short
    # powrót blisko startu wejścia (100.0) → wyjście (waga 0)
    s = strat(_ctx([100, 100, 100, 100, 100.5, 101, 101.5, 102.0, 100.2]))
    assert s.target_weight == 0.0 and "domknięty" in s.reason


def test_gap_fade_time_exit_after_exit_bars() -> None:
    strat = gap_fade(lookback=3, gap_pct=0.01, exit_bars=2, weight=0.35)
    strat(_ctx([100, 100, 100, 100, 100, 100, 102.0]))
    strat(_ctx([100, 100, 100, 100, 100, 100, 102.0, 102.1]))
    s = strat(_ctx([100, 100, 100, 100, 100, 100, 102.0, 102.1, 102.2]))
    assert s.target_weight == 0.0 and "limit 2 świec" in s.reason


def test_gap_fade_no_entry_below_threshold() -> None:
    strat = gap_fade(lookback=4, gap_pct=0.01)
    s = strat(_ctx([100, 100, 100, 100, 100.1, 100.2]))
    assert s.target_weight is None and "poniżej progu" in s.reason


# ------------------------------------------------- integracja z Desk/CI
@pytest.mark.parametrize("name", ["trail_stop", "gap_fade"])
def test_desk_runs_new_strategies(name: str) -> None:
    bars = generate_bars(n=700, seed=13)
    d = Desk(DeskConfig(strategy=name))
    s = d.run(bars)
    assert s["n_fills"] >= 1
    assert len(d.decisions) == len(bars)
    assert "total_pnl" in s
