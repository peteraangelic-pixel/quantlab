"""Testy amnezyjnego B3 (amnesia.py): przyczynowość, koszty, maszyna faz."""
import numpy as np
import pandas as pd
import pytest

from quantlab_research.amnesia import (
    Params,
    Session,
    compute_features,
    evaluate,
    run_online_q,
    run_phase,
    split_sessions,
)


def _synthetic(seed: int = 0, n1: int = 120, n2: int = 45, n3: int = 60) -> Session:
    """Rampa w górę (impuls) → wahanie → zjazd (rozstrzygnięcie w dół)."""
    rng = np.random.default_rng(seed)
    ramp = 2000 + np.cumsum(0.8 + 0.3 * rng.standard_normal(n1))
    chop = ramp[-1] + np.cumsum(0.02 * rng.standard_normal(n2))
    drop = chop[-1] - np.cumsum(0.9 + 0.3 * rng.standard_normal(n3))
    close = np.concatenate([ramp, chop, drop])
    ts = np.arange(len(close), dtype=np.int64) * 60_000
    return Session(ts_ms=ts, open=close, high=close + 0.2, low=close - 0.2, close=close)


def test_phase_shorts_the_breakdown():
    s = _synthetic()
    p = Params()
    pos = run_phase(s, p, fakeout=False)
    assert (pos <= 0).all(), "po wybiciu w dół nie może być longów"
    assert (pos < 0).any(), "maszyna faz powinna wejść short po rozstrzygnięciu"
    warmup = np.argmax(compute_features(s, p).valid)
    assert (pos[:warmup] == 0).all(), "w rozgrzewce okna pozycja musi być 0"


def test_phase_is_causal():
    """Zmiana przyszłości nie może zmienić decyzji z przeszłości."""
    s = _synthetic()
    p = Params()
    full = run_phase(s, p, fakeout=False)
    cut = len(s.close) - 30
    s_cut = Session(s.ts_ms[:cut], s.open[:cut], s.high[:cut], s.low[:cut], s.close[:cut])
    trunc = run_phase(s_cut, p, fakeout=False)
    # ostatni bar krótszej serii ma wymuszony flat — porównujemy do cut-1
    assert np.array_equal(full[: cut - 1], trunc[: cut - 1])


def test_evaluate_costs_by_hand():
    close = np.array([100.0, 101.0, 103.0, 102.0])
    ts = np.arange(4, dtype=np.int64) * 60_000
    s = Session(ts, close, close, close, close)
    pos = np.array([0.0, 1.0, 1.0, 0.0])
    m, net, _ = evaluate([s], [pos], cost_rt=2.0)
    # brutto: 0*(1) + 1*(2) + 1*(-1) = 1; obrót: wejście 1 + wyjście 1 = 2 jedn.
    assert m.gross == pytest.approx(1.0)
    assert m.turnover == pytest.approx(2.0)
    assert m.net == pytest.approx(1.0 - 2.0 * 2.0 / 2)


def test_split_sessions_on_gap():
    ts = np.concatenate([np.arange(10), np.arange(100, 110)]) * 60_000
    df = pd.DataFrame(
        {"ts_ms": ts, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0}
    )
    parts = split_sessions(df)
    assert len(parts) == 2
    assert len(parts[0].close) == 10


def test_online_q_flat_in_warmup_and_bounded():
    s = _synthetic()
    p = Params()
    q = np.zeros((18, 3))
    pos = run_online_q(s, p, np.random.default_rng(42), q, cost_rt=0.47)
    warmup = np.argmax(compute_features(s, p).valid)
    assert (pos[:warmup] == 0).all()
    assert set(np.unique(pos)) <= {-1.0, 0.0, 1.0}
    assert np.isfinite(q).all()


def test_online_q_deterministic_per_seed():
    s = _synthetic()
    p = Params()
    a = run_online_q(s, p, np.random.default_rng(7), np.zeros((18, 3)), 0.47)
    b = run_online_q(s, p, np.random.default_rng(7), np.zeros((18, 3)), 0.47)
    assert np.array_equal(a, b)
