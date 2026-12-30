"""Testy ticklag: wyrównanie zwrotów (zero nakładania przeszłość/przyszłość),
wykrycie syntetycznego wyprzedzenia, maska świeżości kwotowań i koszt
spreadu w teście ekonomicznym."""

import numpy as np
import polars as pl

from quantlab_research.ticklag import _corr_and_null, _returns, economic_check, load_second_grid


def test_zwroty_przeszle_a_przyszle_nie_nakladaja_sie():
    mid = np.exp(np.array([0.0, 1.0, 3.0, 6.0, 10.0]))
    past = _returns(mid, 2, future=False)
    future = _returns(mid, 2, future=True)
    assert np.isnan(past[0]) and np.isnan(past[1])
    assert past[2] == 3.0  # log(mid[2]) - log(mid[0])
    assert future[0] == 3.0  # log(mid[2]) - log(mid[0]) widziane Z PRZODU
    assert np.isnan(future[3]) and np.isnan(future[4])
    # elementarz braku nakładania: past[t] konczy sie w t, future[t] zaczyna w t
    assert past[2] == future[0]


def test_wykrywa_syntetyczne_wyprzedzenie_o_1s():
    rng = np.random.default_rng(5)
    steps = rng.normal(0, 1e-4, 20_000)
    log_a = np.cumsum(steps)
    log_b = np.concatenate(([0.0], log_a[:-1]))  # B powtarza ruch A z opoznieniem 1 s
    a, b = np.exp(log_a), np.exp(log_b)
    corr, z, n = _corr_and_null(_returns(a, 1, future=False), _returns(b, 1, future=True), np.random.default_rng(0), 50)
    assert n > 10_000
    assert corr > 0.99
    assert z > 10
    # kontrola: A nie przewiduje wlasnej przyszlosci (iid przyrosty)
    corr_self, z_self, _ = _corr_and_null(_returns(a, 1, future=False), _returns(a, 1, future=True), np.random.default_rng(0), 50)
    assert abs(corr_self) < 0.05
    assert abs(z_self) < 4


def test_siatka_sekundowa_maskuje_stare_kwotowania(tmp_path):
    base = 1_784_000_000_000
    rows = []
    for sec, price in ((0, 100.0), (1, 101.0), (30, 130.0)):
        rows.append({"symbol": "XAUUSD", "event_ts_ms": base + sec * 1000, "bid": price - 0.05, "ask": price + 0.05})
    pl.DataFrame(rows).write_parquet(tmp_path / "ticks-test.parquet")
    grid = load_second_grid(str(tmp_path), symbols=("XAUUSD",), max_stale_s=5)
    mid = grid["mid"]["XAUUSD"]
    assert mid[0] == 100.0 and mid[1] == 101.0
    assert mid[6] == 101.0  # forward-fill w limicie
    assert np.isnan(mid[10])  # starsze niz max_stale_s
    assert mid[30] == 130.0


def test_ekonomia_placi_pelny_spread():
    rng = np.random.default_rng(9)
    steps = rng.normal(0, 1e-5, 20_000)  # ruchy duzo mniejsze niz spread
    log_a = np.cumsum(steps)
    log_b = np.concatenate(([0.0], log_a[:-1]))
    grid = {"mid": {"A": np.exp(log_a), "B": 100.0 * np.exp(log_b)}, "median_spread": {"A": 0.01, "B": 0.5}}
    cell = {"leader": "A", "target": "B", "lookback_s": 1, "horizon_s": 1, "corr": 1.0, "z": 99.0}
    result = economic_check(grid, cell)
    assert result["trades"] > 100
    assert result["gross_mean_px"] > 0  # sygnal idealny...
    assert result["net_mean_px"] < 0  # ...ale spread go zjada
