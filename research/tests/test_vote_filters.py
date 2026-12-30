"""Testy filtrów composite_vote (@TheoShipsIt) — punkt 5 z listy postów.

Filtry wiążą tylko NOWE wejścia/zwiększenia ekspozycji; wyjścia przechodzą
zawsze. Brak danych = brak wejścia (nie zgadujemy). BTC-filter jest tu
proxy (EMA na tym samym instrumencie) — pełny cross-market: crossmarket.py.
"""

from __future__ import annotations

import polars as pl

from quantlab_research.desk.desk import Desk, DeskConfig
from quantlab_research.desk.signals import (
    Signal,
    SignalContext,
    composite_vote,
)
from quantlab_research.desk.synthetic import generate_bars


def _ctx(closes, volumes=None, ind=None, position=0.0) -> SignalContext:
    closes = [float(c) for c in closes]
    if volumes is None:
        volumes = [100.0] * len(closes)
    bars = pl.DataFrame({
        "ts_ms": [i * 60_000 for i in range(len(closes))],
        "open": closes, "high": closes, "low": closes, "close": closes,
        "volume": [float(v) for v in volumes], "ticks": [0] * len(closes),
    })
    return SignalContext(ts_ms=(len(closes) - 1) * 60_000, symbol="T",
                         price=closes[-1], bars=bars, ind=ind or {}, position=position)


def _ind(vol_sma=None, ema_fast=None, ema_slow=None) -> dict:
    out: dict = {}
    if vol_sma is not None:
        out["vol_sma"] = [float(vol_sma)]
    if ema_fast is not None:
        out["ema_fast"] = [float(ema_fast)]
    if ema_slow is not None:
        out["ema_slow"] = [float(ema_slow)]
    return out


def _vote_long():
    return [(lambda c: Signal(0.5, "long!"), 0.5), (lambda c: Signal(0.5, "long!"), 0.5)]


def _vote_short():
    return [(lambda c: Signal(-0.5, "short!"), 0.5), (lambda c: Signal(-0.5, "short!"), 0.5)]


# ------------------------------------------------------- filtr wolumenu
def test_volume_filter_no_data_blocks_entry() -> None:
    strat = composite_vote(strategies=_vote_long(), min_vol_ratio=1.5)
    s = strat(_ctx([100, 100, 100], volumes=[1, 1, 1], ind={}))
    assert s.target_weight is None
    assert "brak danych vol_sma" in s.reason


def test_volume_filter_blocks_dead_volume_entry() -> None:
    strat = composite_vote(strategies=_vote_long(), min_vol_ratio=2.0)
    s = strat(_ctx([100, 100, 100], volumes=[100, 100, 50], ind=_ind(vol_sma=100)))
    assert s.target_weight is None and "0.50x < 2.00x" in s.reason
    s = strat(_ctx([100, 100, 100], volumes=[100, 100, 300], ind=_ind(vol_sma=100)))
    assert s.target_weight == 0.5  # 3x → wejście przechodzi


def test_volume_filter_does_not_block_same_direction_hold() -> None:
    # pozycja LONG + głos long = nie zwiększa w kierunku przefiltrowanym;
    # filtr nie może uniemożliwić desku utrzymania/redukcji pozycji
    strat = composite_vote(strategies=_vote_long(), min_vol_ratio=2.0)
    s = strat(_ctx([100, 100, 100], volumes=[100, 100, 50], ind=_ind(vol_sma=100),
                   position=0.5))
    assert "filtr wolumenu" not in s.reason


# -------------------------------------------------------- filtr trendu
def test_trend_filter_blocks_counter_trend_entry() -> None:
    strat = composite_vote(strategies=_vote_short(), trend_filter=True)
    s = strat(_ctx([100, 100], ind=_ind(ema_fast=101, ema_slow=100)))
    assert s.target_weight is None and "filtr trendu" in s.reason
    s = strat(_ctx([100, 100], ind=_ind(ema_fast=99, ema_slow=100)))
    assert s.target_weight == -0.5  # z trendem → przechodzi


def test_trend_filter_blocks_long_above_slow_ema() -> None:
    strat = composite_vote(strategies=_vote_long(), trend_filter=True)
    s = strat(_ctx([100, 100], ind=_ind(ema_fast=99, ema_slow=100)))
    assert s.target_weight is None and "long pod EMA slow" in s.reason


def test_trend_filter_no_ema_data_blocks_entry() -> None:
    strat = composite_vote(strategies=_vote_long(), trend_filter=True)
    s = strat(_ctx([100, 100], ind={}))
    assert s.target_weight is None and "brak danych EMA" in s.reason


# -------------------------------------------------------- wariant bazowy
def test_default_composite_unchanged() -> None:
    strat = composite_vote(strategies=_vote_long())
    s = strat(_ctx([100, 100]))
    assert s.target_weight == 0.5


# ------------------------------------------------------- integracja Desk
def test_desk_runs_composite_with_filters() -> None:
    bars = generate_bars(n=700, seed=19)
    d = Desk(DeskConfig(strategy="vote", strategy_params={
        "min_vol_ratio": 1.2, "trend_filter": True}))
    s = d.run(bars)
    assert s["n_fills"] >= 0
    blocked = [x for x in d.decisions if "filtr" in (x["signal_reason"] or "")]
    assert all(x["fill"] is None for x in blocked)  # zablokowane = bez filli
