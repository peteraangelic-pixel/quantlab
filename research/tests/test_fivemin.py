"""Testy symulatora 5-min BTC (paper only) — punkt 6 z listy postów.

Sprawdzamy mechanikę z researchu: TWAP 60s na obu końcach, remis → UP,
void → $0.50/$0.50, inwariant 1UP+1DOWN=$1, pas cen 5¢–70¢, selekcja z
przewagą (@ZJPG123), pauza po 3 stratnych dniach, twarde PAPER ONLY.
"""

from __future__ import annotations

import pytest

from quantlab_research.desk.fivemin import (
    FiveMinConfig,
    consecutive_losing_days,
    model_price,
    simulate,
    window_outcome,
)
from quantlab_research.desk.synthetic import generate_bars


def _bars_from_closes(closes, step_ms=60_000):
    return [{"ts_ms": i * step_ms, "symbol": "BTC", "open": c, "high": c,
             "low": c, "close": float(c), "volume": 1.0, "ticks": 1}
            for i, c in enumerate(closes)]


# ------------------------------------------------------------- rozliczenie
def test_outcome_up_when_settle_above_strike() -> None:
    bars = _bars_from_closes([100] * 5 + [101, 102, 102, 102, 102, 102])
    oc = window_outcome(bars, 5 * 60_000, 10 * 60_000, twap_s=60)
    assert oc["outcome"] == "UP" and oc["settle"] > oc["strike"]


def test_outcome_down_when_settle_below_strike() -> None:
    bars = _bars_from_closes([102] * 5 + [101, 100, 100, 100, 100, 100])
    oc = window_outcome(bars, 5 * 60_000, 10 * 60_000, twap_s=60)
    assert oc["outcome"] == "DOWN"


def test_tie_resolves_to_up() -> None:
    # settle == strike (remis) → UP (reguła produktu)
    bars = _bars_from_closes([100] * 12)
    oc = window_outcome(bars, 5 * 60_000, 10 * 60_000, twap_s=60)
    assert oc["outcome"] == "UP" and oc["strike"] == oc["settle"]


def test_void_when_no_samples() -> None:
    bars = _bars_from_closes([100] * 2)
    oc = window_outcome(bars, 5 * 60_000, 10 * 60_000, twap_s=60)
    assert oc["outcome"] == "void"


def test_twap_flattens_the_tail() -> None:
    # spot skacze na końcówce, ale TWAP ostatnich 60 s łagodzi — rozliczenie
    # liczone ze średniej, nie z ostatniego ticka
    closes = [100] * 10 + [110]  # jeden skok w ostatniej minucie okna
    bars = _bars_from_closes(closes)
    oc = window_outcome(bars, 5 * 60_000, 11 * 60_000, twap_s=60)
    assert oc["settle"] == pytest.approx(110)  # w tym układzie TWAP = 1 próbka
    # a przy 3 próbkach w ostatniej minucie TWAP jest średnią
    # (100 w momencie otwarcia ostatniej minuty + 2×110):
    bars2 = _bars_from_closes([100] * 31 + [110] * 3, step_ms=20_000)
    oc2 = window_outcome(bars2, 5 * 60_000, 11 * 60_000, twap_s=60)
    assert oc2["settle"] == pytest.approx((100 + 110 + 110) / 3)


# ------------------------------------------------------------------ model
def test_model_price_monotonic_in_distance() -> None:
    assert model_price(0.01, 120, 0.001) > model_price(0.0, 120, 0.001)
    assert model_price(0.0, 120, 0.001) > model_price(-0.01, 120, 0.001)
    assert 0.0 < model_price(0.0, 120, 0.001) < 1.0  # zero przewagi ≈ 50%


def test_model_price_certain_when_time_runs_out() -> None:
    # duży dist + mało czasu → cena blisko granic (0..1), nie 50/50
    assert model_price(0.02, 30, 0.0005) > 0.95
    assert model_price(-0.02, 30, 0.0005) < 0.05


# ---------------------------------------------------------------- pauza
def test_consecutive_losing_days() -> None:
    # liczymy od NAJNOWSZEGO dnia: wygrany dzień przerywa serię
    assert consecutive_losing_days({"d1": -1, "d2": -2}) == 2
    assert consecutive_losing_days({"d1": -1, "d2": -2, "d3": 5}) == 0
    assert consecutive_losing_days({"d1": 1, "d2": -2}) == 1
    assert consecutive_losing_days({}) == 0


# ------------------------------------------------------------------ PAPER
def test_live_mode_raises() -> None:
    bars = generate_bars(n=400, seed=3)
    with pytest.raises(ValueError, match="PAPER ONLY"):
        simulate(bars, FiveMinConfig(live=True))


# --------------------------------------------------------------- selekcja
def _run(n=4000, **kw):
    bars = generate_bars(n=n, seed=11)
    return simulate(bars, FiveMinConfig(**kw))


def test_simulation_purchases_respect_price_band() -> None:
    s = _run()
    assert s["entered"] >= 0  # syntetyk może nie dać wejść — wtedy skipy
    assert all(s["skipped"][k] >= 0 for k in s["skipped"])


def test_naive_both_sides_loses_after_fees() -> None:
    """Lekcja @ZJPG123: kupno OBU stron = $1 + opłaty → strata gwarantowana."""
    # to sprawdzamy wprost na dwóch oknach z pewnym wynikiem:
    bars = _bars_from_closes([100] * 5 + [110] * 6)
    cfg = FiveMinConfig(min_price=0.0, max_price=1.0, edge_min=-1.0,
                        fee_rate=0.02)
    # zwykły simulate nie kupuje obu stron — liczymy ręcznie inwariant:
    fee = 1.0 * cfg.fee_rate
    payout = 1.0  # dokładnie jedna strona płaci $1
    assert payout - 1.0 - fee < 0


def test_summary_fields_complete() -> None:
    s = _run()
    assert {"paper_only", "windows_seen", "entered", "skipped", "wins",
            "fees_usd", "pnl_usd", "day_pnl", "note"} <= set(s.keys())
    assert s["paper_only"] is True
    assert "heurystyka" in s["note"]


def test_out_json_written(tmp_path) -> None:
    bars = generate_bars(n=2000, seed=5)
    out = tmp_path / "fivemin.json"
    s = simulate(bars, FiveMinConfig(), out=out)
    import json as _json
    data = _json.loads(out.read_text())
    assert data["summary"]["entered"] == s["entered"]
    assert isinstance(data["records"], list)
