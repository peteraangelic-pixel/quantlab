"""Testy eksperymentu trener+DSR: diagnostyka błędów, reguły trenerów,
odporność LLMCoach na złe odpowiedzi, eksperyment end-to-end na szumie."""

import json
import math
import random

import numpy as np
import pytest

from quantlab_research.backtest import InstrumentSpec
from quantlab_research.coach import (
    DAY_MS,
    HeuristicCoach,
    LLMCoach,
    NullCoach,
    RandomCoach,
    TrendParams,
    diagnose,
    make_strategy,
    random_population,
    run_coaching_experiment,
)
from quantlab_research.backtest import ExecParams, run

SPEC = InstrumentSpec("TEST", 1.0, 0.0)
H = 3_600_000

BASE = TrendParams(
    lookback_ms=12 * H,
    enter_bp=20.0,
    trail_bp=20.0,
    max_hold_ms=48 * H,
    cooldown_ms=0,
)


def _trending_ticks(n_hours: int = 400, drift: float = 3.0) -> list[dict]:
    """Pseudo-ticki H1 z wyraźnym trendem w górę (drift USD/h od 1000)."""
    out = []
    px = 1000.0
    for h in range(n_hours):
        px += drift
        out.append(
            {"recv_ts_ms": (h + 1) * H, "bid": px, "ask": px + 0.5}
        )
    return out


def test_params_clamped():
    p = TrendParams(1, 0.01, 9999.0, 1, 10**12).clamped()
    assert p.lookback_ms >= H
    assert p.enter_bp >= 0.5
    assert p.trail_bp <= 500.0
    assert p.cooldown_ms <= 30 * DAY_MS


def test_scaled_mnozniki():
    p = BASE.scaled({"enter_bp": 2.0, "max_hold_ms": 0.5})
    assert abs(p.enter_bp - 40.0) < 1e-9
    assert p.max_hold_ms == 24 * H
    assert abs(p.trail_bp - BASE.trail_bp) < 1e-9  # nietknięte


def test_random_population_deterministyczna():
    a = random_population(5, seed=3)
    b = random_population(5, seed=3)
    assert a == b


def test_diagnose_liczy_transakcje_i_winrate():
    ticks = _trending_ticks(300, drift=3.0)
    res = run(iter(ticks), make_strategy(BASE), SPEC, ExecParams(latency_ms=0))
    ts = np.array([t["recv_ts_ms"] for t in ticks])
    mid = np.array([(t["bid"] + t["ask"]) / 2 for t in ticks])
    diag = diagnose(res, ts, mid, BASE)
    assert diag["n_trades"] >= 1
    # W stałym trendzie w górę longi wygrywają
    assert diag["win_rate"] > 0.5


def test_diagnose_early_exit_w_trendzie():
    # Ciasny trail w mocnym trendzie -> wychodzi wcześnie, a cena idzie dalej
    tight = TrendParams(12 * H, 10.0, 3.0, 200 * H, 0)
    ticks = []
    px = 1000.0
    rng = random.Random(0)
    for h in range(600):
        px += 2.0 + rng.uniform(-1.5, 1.5)  # trend z drganiem (wybija trail)
        ticks.append({"recv_ts_ms": (h + 1) * H, "bid": px, "ask": px + 0.5})
    res = run(iter(ticks), make_strategy(tight), SPEC, ExecParams(latency_ms=0))
    ts = np.array([t["recv_ts_ms"] for t in ticks])
    mid = np.array([(t["bid"] + t["ask"]) / 2 for t in ticks])
    diag = diagnose(res, ts, mid, tight)
    assert diag["n_trades"] >= 2
    assert diag["early_exit_frac"] > 0.3  # trener zobaczy "za wcześnie wyszedł"


def test_heuristic_coach_wydluza_cierpliwosc():
    diag = {
        "n_trades": 20,
        "win_rate": 0.5,
        "early_exit_frac": 0.6,
        "timeout_exit_frac": 0.1,
        "cost_share": 0.2,
        "avg_hold_ms": 1000.0,
    }
    p2 = HeuristicCoach().propose(BASE, diag)
    assert p2.trail_bp > BASE.trail_bp  # więcej cierpliwości


def test_heuristic_coach_wybredniejszy_przy_kosztach():
    diag = {
        "n_trades": 200,
        "win_rate": 0.5,
        "early_exit_frac": 0.1,
        "timeout_exit_frac": 0.1,
        "cost_share": 0.9,
        "avg_hold_ms": 1000.0,
    }
    p2 = HeuristicCoach().propose(BASE, diag)
    assert p2.enter_bp > BASE.enter_bp
    assert p2.cooldown_ms > BASE.cooldown_ms


def test_heuristic_coach_luzuje_gdy_nie_handluje():
    diag = {
        "n_trades": 0,
        "win_rate": float("nan"),
        "early_exit_frac": 0.0,
        "timeout_exit_frac": 0.0,
        "cost_share": 0.0,
        "avg_hold_ms": 0.0,
    }
    p2 = HeuristicCoach().propose(BASE, diag)
    assert p2.enter_bp < BASE.enter_bp


def test_random_coach_deterministyczny_po_seedzie():
    d = {"n_trades": 5, "win_rate": 0.5, "early_exit_frac": 0, "timeout_exit_frac": 0, "cost_share": 0, "avg_hold_ms": 0}
    a = RandomCoach(seed=9).propose(BASE, d)
    b = RandomCoach(seed=9).propose(BASE, d)
    assert a == b
    assert a != BASE  # coś zmienił


def test_llm_coach_parsuje_json_i_przycina():
    def fake_client(prompt: str) -> str:
        return 'Oto korekta: {"enter_bp": 5.0, "trail_bp": 1.5} — powodzenia!'

    p2 = LLMCoach(fake_client).propose(BASE, {"n_trades": 3})
    # 5.0 przycięte do 2.0; trail 1.5 zastosowane
    assert abs(p2.enter_bp - BASE.enter_bp * 2.0) < 1e-9
    assert abs(p2.trail_bp - BASE.trail_bp * 1.5) < 1e-9


def test_llm_coach_odporny_na_smieci():
    p2 = LLMCoach(lambda _: "przepraszam, nie wiem").propose(BASE, {"n_trades": 3})
    assert p2 == BASE  # brak zmian zamiast wybuchu


def test_llm_coach_dostaje_diagnostyke_w_promptcie():
    seen = {}

    def spy(prompt: str) -> str:
        seen["prompt"] = prompt
        return "{}"

    LLMCoach(spy).propose(BASE, {"n_trades": 42, "win_rate": 0.31})
    assert "42" in seen["prompt"] and "early_exit" in seen["prompt"]


def test_eksperyment_na_szumie_konczy_sie_i_raportuje():
    # Random walk bez dryfu — żaden trener nie powinien wykazać przewagi.
    rng = random.Random(5)
    ticks = []
    px = 1000.0
    n_hours = int(3.2 * 365 * 24)  # ~3.2 roku -> 1 fold (IS 2 lata + OOS 180 dni)
    for h in range(n_hours):
        px = max(px + rng.gauss(0, 2.0), 100.0)
        ticks.append({"recv_ts_ms": (h + 1) * H, "bid": px, "ask": px + 0.5})
    results = run_coaching_experiment(
        ticks,
        spec=SPEC,
        coaches={"heuristic": HeuristicCoach(), "none": NullCoach()},
        population=6,
        rounds=2,
        is_window_ms=2 * 365 * DAY_MS,
        oos_window_ms=180 * DAY_MS,
        seed=11,
    )
    assert set(results) == {"heuristic", "none"}
    for r in results.values():
        assert len(r.oos_daily) > 30
        assert math.isfinite(r.oos_sharpe)


def test_eksperyment_za_krotka_historia():
    ticks = [{"recv_ts_ms": (h + 1) * H, "bid": 10.0, "ask": 10.1} for h in range(50)]
    with pytest.raises(ValueError, match="za krótka"):
        run_coaching_experiment(
            ticks, spec=SPEC, coaches={"none": NullCoach()}, population=2, rounds=1
        )
