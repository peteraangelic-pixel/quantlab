"""Testy cech międzyrynkowych: transformacje, lead-lag odzyskuje zaszyty lag,
Granger wykrywa zaszytą zależność kierunkową."""

import numpy as np
import pandas as pd
import pytest

from quantlab_research.crossmarket import (
    align,
    best_positive_lag,
    granger_both_directions,
    granger_pvalues,
    lead_lag_correlation,
    subperiod_stability,
    to_stationary,
)


def _bdays(n: int) -> pd.DatetimeIndex:
    return pd.date_range("2015-01-01", periods=n, freq="B", tz="UTC")


def test_to_stationary_log_return():
    s = pd.Series([100.0, 110.0, 121.0])
    lr = to_stationary(s, "log_return")
    assert abs(lr.iloc[0] - np.log(1.1)) < 1e-12
    assert abs(lr.iloc[1] - np.log(1.1)) < 1e-12


def test_to_stationary_diff():
    s = pd.Series([1.0, 3.0, 6.0])
    d = to_stationary(s, "diff")
    assert d.to_list() == [2.0, 3.0]


def test_to_stationary_nieznana():
    with pytest.raises(ValueError):
        to_stationary(pd.Series([1.0]), "boom")  # type: ignore[arg-type]


def test_align_inner_join():
    idx = _bdays(5)
    a = pd.Series([1.0, 2, 3, 4, 5], index=idx)
    b = pd.Series([9.0, 8, 7], index=idx[2:])
    out = align(a, b)
    assert len(out) == 3
    assert list(out.columns) == ["signal", "target"]


def test_lead_lag_odzyskuje_zaszyty_lag():
    # target[t] = signal[t-3]  =>  najsilniejsza korelacja przy lag = 3
    n = 200
    idx = _bdays(n)
    rng = np.random.default_rng(0)
    sig = pd.Series(rng.standard_normal(n), index=idx)
    tgt = sig.shift(3)
    table = lead_lag_correlation(sig, tgt, max_lag=6, min_observations=20)
    best = best_positive_lag(table)
    assert best["lag"] == 3
    assert best["corr"] > 0.99


def test_lead_lag_za_malo_danych():
    idx = _bdays(10)
    s = pd.Series(range(10), index=idx, dtype=float)
    with pytest.raises(ValueError, match="za mało"):
        lead_lag_correlation(s, s, min_observations=100)


def test_subperiod_dzieli_na_pre_post():
    idx = pd.date_range("2021-01-01", periods=600, freq="B", tz="UTC")
    rng = np.random.default_rng(1)
    sig = pd.Series(rng.standard_normal(600), index=idx)
    tgt = sig.shift(2)
    res = subperiod_stability(sig, tgt, max_lag=4, min_observations=20)
    assert set(res) == {"pre", "post"}
    # split 2022-01-01 wypada wewnątrz zakresu -> oba okresy niepuste
    assert len(res["pre"]) > 0 and len(res["post"]) > 0


def test_granger_wykrywa_zaleznosc_kierunkowa():
    # target[t] zależy od signal[t-1]; signal jest niezależny (biały szum).
    n = 300
    idx = _bdays(n)
    rng = np.random.default_rng(42)
    sig_vals = rng.standard_normal(n)
    tgt_vals = np.empty(n)
    tgt_vals[0] = rng.standard_normal()
    for t in range(1, n):
        tgt_vals[t] = 0.7 * sig_vals[t - 1] + 0.3 * rng.standard_normal()
    sig = pd.Series(sig_vals, index=idx)
    tgt = pd.Series(tgt_vals, index=idx)
    both = granger_both_directions(sig, tgt, max_lag=2)
    # signal -> target: silne (niskie p przy lag 1); target -> signal: brak
    assert both["signal_to_target"][1] < 0.01
    assert both["target_to_signal"][1] > 0.05


def test_granger_pvalues_klucze_lagow():
    n = 150
    idx = _bdays(n)
    rng = np.random.default_rng(7)
    sig = pd.Series(rng.standard_normal(n), index=idx)
    tgt = pd.Series(rng.standard_normal(n), index=idx)
    p = granger_pvalues(sig, tgt, max_lag=3)
    assert set(p) == {1, 2, 3}
    assert all(0.0 <= v <= 1.0 for v in p.values())
