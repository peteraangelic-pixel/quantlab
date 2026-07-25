"""Testy silnika tickowego kanonu grid (bid+ask) na tikach syntetycznych. CI-safe."""

import numpy as np
import pandas as pd
import pytest

from quantlab_research.grid_canon.engine import (
    COMMISSION_PER_OZ_SIDE,
    START_EQUITY,
    W1,
    W3,
    VariantCfg,
    gbm_ticks_like,
    run_benchmark,
    run_variant,
)


def make_ticks(prices, start="2026-07-15 06:00", freq_s=10, spread=0.30):
    ts = pd.date_range(start, periods=len(prices), freq=f"{freq_s}s", tz="UTC")
    bid = np.asarray(prices, dtype=float)
    return pd.DataFrame({"ts": ts, "bid": bid, "ask": bid + spread})


def flat_then(prices_after_7, base=4000.0, start_hour=2):
    """Płaski warmup (na ATR) od start_hour do 07:00, potem zadane ceny co 10 s."""
    n_warm = (7 - start_hour) * 360
    warm = list(base + 0.3 * np.sin(np.arange(n_warm) / 7))  # minimalna zmienność dla ATR>0
    return make_ticks(warm + list(prices_after_7),
                      start=f"2026-07-15 0{start_hour}:00")


def test_buy_limit_fills_on_ask_not_bid():
    cfg = VariantCfg(name="t", seed_side=0, n_buy=1, n_sell=0, flat_oz=10,
                     step_atr_mult=1.0, step_clamp_active=True, step_clamp=(6.0, 6.0),
                     basket_tp=0.0, basket_cut=0.0, max_fills_per_day=0)
    # limit buy na open_bid-6; bid dochodzi do limitu, ale ask (bid+0.3) NIE => brak filla
    prices = [4000.0] * 10 + [3994.2] * 50 + [4000.0] * 100
    r = run_variant(cfg, flat_then(prices))
    assert r["fills"] == 0
    # ask schodzi <= limit => fill
    prices = [4000.0] * 10 + [3993.5] * 50 + [4000.0] * 100
    r = run_variant(cfg, flat_then(prices))
    assert r["fills"] == 1


def test_tp_long_realizes_on_bid_at_tp_price():
    cfg = VariantCfg(name="t", seed_side=+1, seed_oz=10, n_buy=0, n_sell=0,
                     tp_per_oz=5.0, basket_tp=0.0, basket_cut=0.0, max_fills_per_day=0)
    # seed long po ask=4000.3; tp=4005.3; bid musi dojść do 4005.3
    prices = [4000.0] * 10 + [4005.0] * 30 + [4005.4] * 30 + [4000.0] * 60
    r = run_variant(cfg, flat_then(prices))
    # pnl = (4005.3-4000.3)*10 - komisje 2 strony
    exp = 5.0 * 10 - 2 * COMMISSION_PER_OZ_SIDE * 10
    assert r["net"] == pytest.approx(exp, abs=0.01)


def test_flatten_at_21_no_overnight():
    cfg = VariantCfg(name="t", seed_side=+1, seed_oz=10, n_buy=0, n_sell=0,
                     tp_per_oz=1e9, basket_tp=0.0, basket_cut=0.0)
    n = (22 - 2) * 360  # 02:00 -> 22:00
    ticks = make_ticks([4000.0 + 0.3 * np.sin(i / 7) for i in range(n)],
                       start="2026-07-15 02:00")
    r = run_variant(cfg, ticks)
    assert r["warned_overnight"] is False
    assert r["fills"] == 1  # seed otwarty i zamknięty flattenem


def test_margin_gate_blocks_oversized_fill():
    cfg = VariantCfg(name="t", seed_side=0, n_buy=1, n_sell=0, flat_oz=5000,
                     step_atr_mult=1.0, step_clamp=(6.0, 6.0),
                     basket_tp=0.0, basket_cut=0.0, max_fills_per_day=0)
    # 5000 oz * 4000 / 30 = 666k >> 0.5*10k => blok
    prices = [4000.0] * 10 + [3990.0] * 50 + [4000.0] * 60
    r = run_variant(cfg, flat_then(prices))
    assert r["fills"] == 0
    assert r["margin_block_rate"] == 1.0


def test_w1_basket_cut_flattens_and_stops_day():
    cfg = VariantCfg(name="t", seed_side=-1, seed_oz=10, n_buy=0, n_sell=0,
                     tp_per_oz=1e9, basket_tp=0.0, basket_cut=-500.0)
    # short 10 oz po bid 4000; wzrost do 4051 => floating -510 (ask) => cut
    prices = [4000.0] * 10 + [4051.0] * 30 + [4000.0] * 300
    r = run_variant(cfg, flat_then(prices))
    assert r["cuts"] == 1
    assert r["net"] < -500


def test_w2_window_blocks_new_fills_12_15():
    cfg = VariantCfg(name="t", seed_side=0, n_buy=1, n_sell=0, flat_oz=10,
                     step_atr_mult=1.0, step_clamp=(6.0, 6.0), basket_tp=0.0,
                     basket_cut=0.0, block_fill_hours=(12, 13, 14), max_fills_per_day=0)
    # cena schodzi pod limit dopiero o ~12:30 i wraca przed 15:00 => fill zablokowany
    n_warm = 10 * 360  # 02:00->12:00
    warm = [4000.0 + 0.3 * np.sin(i / 7) for i in range(n_warm)]
    dip = [3990.0] * 180 + [4000.0] * 300
    ticks = make_ticks(warm + dip, start="2026-07-15 02:00")
    r = run_variant(cfg, ticks)
    assert r["fills"] == 0
    assert r["blocked_window"] > 0


def test_benchmark_al_intraday_costs():
    n = (22 - 6) * 360
    ticks = make_ticks([4000.0] * n, start="2026-07-15 06:00")
    r = run_benchmark("AL_intraday", ticks)
    # cena płaska: strata = spread + komisje na 60 oz
    exp = -(0.30 * 60) - 2 * COMMISSION_PER_OZ_SIDE * 60
    assert r["net"] == pytest.approx(exp, abs=0.01)


def test_gbm_preserves_time_axis_and_spread():
    n = 2000
    rng = np.random.default_rng(7)
    prices = 4000 + np.cumsum(rng.standard_normal(n) * 0.2)
    ticks = make_ticks(prices)
    synth = gbm_ticks_like(ticks, seed=1)
    assert (synth["ts"].to_numpy() == ticks["ts"].to_numpy()).all()
    assert np.allclose(synth["ask"] - synth["bid"], ticks["ask"] - ticks["bid"])
    assert not np.allclose(synth["bid"], ticks["bid"])


def test_w1_w3_frozen_params():
    # zamrożenie specu — jak ktoś to zmieni, test ma krzyczeć
    assert W1.seed_side == -1 and W1.ladder_oz == (10, 12, 14, 17, 20)
    assert W1.basket_tp == 420.0 and W1.basket_cut == -2160.0
    assert W3.n_buy == 3 and W3.n_sell == 3 and W3.step_atr_mult == 1.5
    assert W3.daily_stop == -800.0 and W3.basket_tp == 0.0
