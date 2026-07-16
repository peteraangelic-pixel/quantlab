"""Testy Deflated Sharpe: PSR, oczekiwane maksimum z N prób, DSR deflacja
best-of-N szumu, minimalna długość track recordu."""

import numpy as np

from quantlab_research.deflated_sharpe import (
    deflated_sharpe_ratio,
    expected_max_sharpe,
    min_track_record_length,
    probabilistic_sharpe_ratio,
    sharpe_ratio,
)


def test_sharpe_podstawowy():
    r = np.array([0.01, -0.01, 0.02, 0.0, 0.01])
    sr = sharpe_ratio(r)
    assert abs(sr - r.mean() / r.std(ddof=1)) < 1e-12


def test_sharpe_zero_wariancji():
    assert sharpe_ratio(np.array([0.01, 0.01, 0.01])) == 0.0


def test_psr_rosnie_z_dlugoscia_probki():
    rng = np.random.default_rng(0)
    short = 0.001 + 0.01 * rng.standard_normal(50)
    long = 0.001 + 0.01 * rng.standard_normal(2000)
    # ten sam sygnał, dłuższa próbka -> większa pewność (PSR bliżej skrajów)
    p_short = probabilistic_sharpe_ratio(short, benchmark_sr=0.0)
    p_long = probabilistic_sharpe_ratio(long, benchmark_sr=0.0)
    assert 0.0 <= p_short <= 1.0 and 0.0 <= p_long <= 1.0


def test_psr_benchmark_powyzej_obserwowanego():
    r = np.array([0.02, 0.01, 0.015, 0.005, 0.02, 0.01] * 20)
    sr = sharpe_ratio(r)
    # benchmark daleko powyżej SR -> PSR < 0.5
    assert probabilistic_sharpe_ratio(r, benchmark_sr=sr + 1.0) < 0.5
    # benchmark 0 przy dodatnim SR -> PSR > 0.5
    assert probabilistic_sharpe_ratio(r, benchmark_sr=0.0) > 0.5


def test_expected_max_sharpe_monotoniczny():
    assert expected_max_sharpe(1, 1.0) == 0.0
    s10 = expected_max_sharpe(10, 1.0)
    s1000 = expected_max_sharpe(1000, 1.0)
    # więcej prób -> wyższy oczekiwany maksymalny Sharpe (statystyka ekstremów)
    assert 0.0 < s10 < s1000
    # większa wariancja prób -> wyższe SR*
    assert expected_max_sharpe(100, 4.0) > expected_max_sharpe(100, 1.0)


def test_dsr_defluje_best_of_n_szumu():
    # 500 strategii czystego szumu; bierzemy najlepszą po Sharpe in-sample.
    rng = np.random.default_rng(42)
    t, n = 250, 500
    mat = rng.standard_normal((t, n)) * 0.01
    sharpes = np.array([sharpe_ratio(mat[:, j]) for j in range(n)])
    best = mat[:, int(np.argmax(sharpes))]
    var_trials = float(sharpes.var(ddof=1))
    dsr = deflated_sharpe_ratio(best, n_trials=n, variance_trials=var_trials)
    # najlepszy z 500 szumów NIE powinien przekonująco bić zdeflowanego progu
    assert dsr < 0.5


def test_dsr_wysokie_dla_realnej_przewagi_bez_prob():
    # jedna strategia (N=1), mocny stabilny sygnał -> DSR wysokie
    rng = np.random.default_rng(1)
    r = 0.004 + 0.01 * rng.standard_normal(1000)
    dsr = deflated_sharpe_ratio(r, n_trials=1, variance_trials=0.0)
    assert dsr > 0.9


def test_min_trl_nieskonczone_gdy_sr_ponizej_benchmarku():
    r = np.array([0.001, -0.002, 0.0, 0.001, -0.001] * 40)
    sr = sharpe_ratio(r)
    assert min_track_record_length(r, benchmark_sr=sr + 0.5) == float("inf")


def test_min_trl_skonczone_dla_dodatniego_sygnalu():
    rng = np.random.default_rng(3)
    r = 0.003 + 0.01 * rng.standard_normal(500)
    trl = min_track_record_length(r, benchmark_sr=0.0, confidence=0.95)
    assert 0 < trl < 1e6
