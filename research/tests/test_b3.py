"""Testy portu B3: brak look-ahead, księgowanie kosztów, parytet RNG ramion,
kolejność sygnałów zgodna z b3_full_battery.py oraz (wolne, za flagą
QL_B3_ANCHORS=1) kotwice replikacji co do centa na kanonicznych danych."""

import os

import numpy as np
import pandas as pd
import pytest

from quantlab_research.b3 import (
    ACTION,
    B3,
    HYBRID_BINARY,
    SIGNAL_ORDER,
    Arm,
    Market,
    arena_hash_status,
    always_flat,
    always_long,
    evaluate_q,
    fixed_policy,
    prepare_market,
    run_legacy_tournament,
    train_q,
    vol_targeted_al,
)


def synthetic_market(bars: int = 12) -> Market:
    return Market(
        target="TEST",
        signals=("S1", "S2", "S3"),
        index=pd.date_range("2025-01-01", periods=bars, freq="h", tz="UTC"),
        state=np.zeros(bars, dtype=np.int8),
        forward_pnl=np.ones(bars),
        high_vol=np.array([False, True] * (bars // 2)),
        inverse_vol_size=np.array([1.0, 2.0] * (bars // 2)),
        cost_round_turn=2.0,
    )


def test_ostatni_bar_nie_jest_handlowany():
    market = synthetic_market()
    assert evaluate_q(fixed_policy(2), market, 0, 4, B3).gross == 3.0


def test_sizing_hybrydy_z_biezacego_bara_nie_z_poczatku_serii():
    market = synthetic_market()
    # bary 4..6: high_vol = False, True, False -> 1.5 + 0.5 + 1.5
    assert evaluate_q(fixed_policy(2), market, 4, 8, HYBRID_BINARY).gross == 3.5


def test_koszt_pol_round_turnu_za_kazda_zmiane_akcji():
    market = synthetic_market()
    market.state[:] = np.array([0, 1] * 6, dtype=np.int8)
    q = np.zeros((16, 3))
    q[0, 2] = 1.0  # stan 0 -> long
    q[1, 0] = 1.0  # stan 1 -> short
    result = evaluate_q(q, market, 0, 4, B3)
    assert result.gross == 1.0  # +1 -1 +1
    assert result.turnover == 3  # start z flat, potem kazdy bar zmienia
    assert result.net == 1.0 - 3 * market.cost_round_turn / 2


def test_sizing_ciagly_placi_za_zmiane_rozmiaru_pozycji():
    market = synthetic_market()
    arm = Arm("hybrid_continuous", sizing="continuous")
    result = evaluate_q(fixed_policy(2), market, 0, 4, arm)
    # pozycje 1, 2, 1 -> delty |1-0| + |2-1| + |1-2| = 3 jednostki obrotu
    assert result.gross == 4.0
    assert result.turnover == 3.0
    assert result.net == 4.0 - 3 * market.cost_round_turn / 2


def test_always_flat_nie_placi_i_nie_zarabia():
    market = synthetic_market()
    result = always_flat(market, 0, 8)
    assert result.gross == 0.0 and result.net == 0.0 and result.turnover == 0


def test_ramie_kosztowe_z_zerowa_oplata_jest_bitowo_rowne_b3():
    market = synthetic_market(bars=64)
    market.state[:] = (np.arange(64) % 16).astype(np.int8)
    rng_a, rng_b = np.random.default_rng(7), np.random.default_rng(7)
    hyper = (0.1, 0.1, 0.5, 0.3)
    q_a = train_q(np.zeros((16, 3)), market, 0, 60, hyper, rng_a, 2, B3)
    q_b = train_q(np.zeros((16, 3)), market, 0, 60, hyper, rng_b, 2, Arm("b3_cost", cost_in_reward=0.0))
    np.testing.assert_array_equal(q_a, q_b)


def test_ramie_kosztowe_z_dodatnia_oplata_zmienia_wartosci_q_nie_rng():
    market = synthetic_market(bars=64)
    market.state[:] = (np.arange(64) % 16).astype(np.int8)
    hyper = (0.1, 0.1, 0.5, 0.3)
    q_base = train_q(np.zeros((16, 3)), market, 0, 60, hyper, np.random.default_rng(7), 2, B3)
    q_cost = train_q(np.zeros((16, 3)), market, 0, 60, hyper, np.random.default_rng(7), 2, Arm("b3_cost", cost_in_reward=2.0))
    assert not np.array_equal(q_base, q_cost)


def test_sampler_bitowo_rowny_choice():
    """Szybki sampler w train_q musi konsumowac RNG identycznie jak
    Generator.choice(3, p=...) — inaczej kotwice replikacji padna."""
    rng_choice = np.random.default_rng(123)
    rng_manual = np.random.default_rng(123)
    prob_rng = np.random.default_rng(7)
    for _ in range(20_000):
        raw = prob_rng.random(3) + 1e-9
        p = raw / raw.sum()
        expected = rng_choice.choice(3, p=p)
        cdf = np.cumsum(p)
        cdf /= cdf[-1]
        actual = int(np.searchsorted(cdf, rng_manual.random(), side="right"))
        assert actual == expected


def test_kolejnosc_sygnalow_jak_w_baterii_eksp14():
    assert SIGNAL_ORDER["XAUUSD"] == ("EURUSD", "US500", "BTCUSD")
    assert SIGNAL_ORDER["BTCUSD"] == ("EURUSD", "US500", "XAUUSD")
    assert SIGNAL_ORDER["US500"] == ("EURUSD", "BTCUSD", "XAUUSD")
    assert SIGNAL_ORDER["EURUSD"] == ("US500", "BTCUSD", "XAUUSD")


def _write_series(path, rng, bars, start_price):
    ts = (pd.date_range("2024-01-01", periods=bars, freq="h", tz="UTC").astype(np.int64) // 10**6)
    close = start_price + np.cumsum(rng.normal(0, 0.5, bars))
    frame = pd.DataFrame(
        {"timestamp": ts, "open": close + 0.1, "high": close + 0.2, "low": close - 0.2, "close": close}
    )
    frame.to_csv(path, index=False)


def test_stan_i_zmiennosc_bez_spojrzenia_w_przyszlosc(tmp_path):
    rng = np.random.default_rng(3)
    bars, cut = 2600, 2500
    files = {}
    for name in ("XAUUSD", "EURUSD", "US500", "BTCUSD"):
        full = tmp_path / f"{name}.csv"
        _write_series(full, rng, bars, 500.0 + 50 * len(files))
        files[name] = full
    truncated = {}
    for name, path in files.items():
        frame = pd.read_csv(path).iloc[:cut]
        short = tmp_path / f"{name}_short.csv"
        frame.to_csv(short, index=False)
        truncated[name] = short
    full_market = prepare_market("XAUUSD", files)
    short_market = prepare_market("XAUUSD", truncated)
    n = len(short_market.state)
    np.testing.assert_array_equal(full_market.state[:n], short_market.state)
    np.testing.assert_array_equal(full_market.high_vol[:n], short_market.high_vol)
    np.testing.assert_allclose(full_market.inverse_vol_size[:n], short_market.inverse_vol_size)


ANCHORS_ENABLED = os.environ.get("QL_B3_ANCHORS") == "1"


@pytest.mark.skipif(not ANCHORS_ENABLED, reason="wolny test kotwic; ustaw QL_B3_ANCHORS=1")
def test_kotwica_xauusd_seed42_co_do_centa():
    assert all(arena_hash_status().values()), "pliki niekanoniczne"
    market = prepare_market("XAUUSD")
    result = run_legacy_tournament(market, 42, B3).median
    assert round(result.gross, 2) == 1616.15
    assert round(result.net, 2) == 1131.69
    assert result.turnover == 1991
    n = len(market.state)
    assert round(always_long(market, n // 2, n).gross, 2) == 1829.28


@pytest.mark.skipif(not ANCHORS_ENABLED, reason="wolny test kotwic; ustaw QL_B3_ANCHORS=1")
def test_kotwica_btcusd_mediana_seedow_1_42_555():
    assert all(arena_hash_status().values()), "pliki niekanoniczne"
    market = prepare_market("BTCUSD")
    nets = [run_legacy_tournament(market, seed, B3).median.net for seed in (1, 42, 555)]
    assert round(float(np.median(nets)), 0) == 4753


def test_vol_targeted_al_binarny_koszt_tylko_wejscia():
    market = synthetic_market()
    result = vol_targeted_al(market, 0, 4, continuous=False, charge_rebalances=False)
    assert result.gross == 3.5
    assert result.net == 2.5
