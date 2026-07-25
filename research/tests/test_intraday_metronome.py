"""Testy T2/T3: instancje okien, kontynuacja, kontrola przesunięcia, bramka."""
import numpy as np
import pandas as pd
import pytest

from quantlab_research.amnesia import Params, Session, run_phase
from quantlab_research.intraday_metronome import (
    Trade,
    _shift_windows,
    _window_instances,
    entry_gate_mask,
    run_t2,
    run_windows_arm,
    shift_for_seed,
)
from quantlab_research.vol_windows import US_MACRO, windows_for


def _day_bars(n_days: int = 10, drift_in_window: float = 0.5) -> pd.DataFrame:
    """Syntetyczne M5: poza oknem płasko, w oknie 12–15 UTC stały dryf
    w górę zaczynający się OD RAZU (follow po 15 min powinien go łapać)."""
    rows = []
    price = 1000.0
    start = pd.Timestamp("2025-01-06", tz="UTC")  # poniedziałek
    for d in range(n_days):
        day = start + pd.Timedelta(days=d)
        if day.dayofweek >= 5:
            continue
        for m in range(0, 24 * 60, 5):
            ts = day + pd.Timedelta(minutes=m)
            step = drift_in_window if 12 <= ts.hour <= 15 else 0.0
            new = price + step
            rows.append((int(ts.value // 10**6), price, max(price, new), min(price, new), new))
            price = new
    return pd.DataFrame(rows, columns=["ts_ms", "open", "high", "low", "close"])


def test_window_instances_are_contiguous_and_in_hours():
    df = _day_bars(5)
    inst = _window_instances(df["ts_ms"].to_numpy(), 5, (US_MACRO,))
    assert len(inst) == 5  # po jednej instancji na dzień roboczy
    for i0, i1 in inst:
        hrs = pd.to_datetime(df["ts_ms"].to_numpy()[i0:i1], unit="ms", utc=True).hour
        assert set(hrs) <= {12, 13, 14, 15}
        assert i1 - i0 == 48  # 4 h × 12 barów M5


def test_follow_catches_window_drift_and_fade_loses():
    df = _day_bars(10)
    follow = run_windows_arm(df, (US_MACRO,), 5, cost_rt=0.0, mode="follow")
    fade = run_windows_arm(df, (US_MACRO,), 5, cost_rt=0.0, mode="fade")
    assert sum(t.gross for t in follow) > 0
    assert sum(t.gross for t in fade) < 0


def test_shift_control_sees_no_drift():
    df = _day_bars(10)
    shifted = _shift_windows((US_MACRO,), 6)  # 18-21 UTC: płasko
    trades = run_windows_arm(df, shifted, 5, cost_rt=0.0, mode="follow")
    assert sum(abs(t.gross) for t in trades) == pytest.approx(0.0)


def test_shift_for_seed_avoids_overlap():
    w = windows_for("USDJPY")  # 12-15 + 07
    for seed in (1, 42, 555):
        sh = shift_for_seed(w, seed)
        real = {12, 13, 14, 15, 7}
        shifted = {(h + sh) % 24 for h in real}
        assert not (real & shifted)


def test_entry_gate_blocks_out_of_window_entries():
    # syntetyczna sesja amnesia z wybiciem — bramka all-False blokuje wejścia
    rng = np.random.default_rng(0)
    ramp = 2000 + np.cumsum(0.8 + 0.3 * rng.standard_normal(120))
    chop = ramp[-1] + np.cumsum(0.02 * rng.standard_normal(45))
    drop = chop[-1] - np.cumsum(0.9 + 0.3 * rng.standard_normal(60))
    close = np.concatenate([ramp, chop, drop])
    ts = np.arange(len(close), dtype=np.int64) * 60_000
    s = Session(ts_ms=ts, open=close, high=close + 0.2, low=close - 0.2, close=close)
    p = Params()
    free = run_phase(s, p, fakeout=False)
    gated = run_phase(s, p, fakeout=False, entry_gate=np.zeros(len(close), dtype=bool))
    assert (free != 0).any()
    assert not (gated != 0).any()


def test_gate_mask_covers_margins():
    df = _day_bars(3)
    ts = df["ts_ms"].to_numpy()
    gate = entry_gate_mask(ts, "XAUUSD", 5)
    dt = pd.to_datetime(ts, unit="ms", utc=True)
    # bar 11:35 (25 min przed oknem) ma być w bramce, 10:00 nie
    assert gate[(dt.hour == 11) & (dt.minute == 35)].all()
    assert not gate[(dt.hour == 10) & (dt.minute == 0)].any()
    # 60 min po końcu okna (16:55) w bramce, 17:05 poza
    assert gate[(dt.hour == 16) & (dt.minute == 55)].all()
    assert not gate[(dt.hour == 17) & (dt.minute == 5)].any()


def test_run_t2_smoke():
    df = _day_bars(12)
    res = run_t2(df, "XAUUSD", 5, cost_rt=0.1, seeds=(1, 42))
    assert res["arms"]["follow"]["half1"]["n"] > 0
    assert "median_net" in res["arms"]["shift_follow"]["half1"]
