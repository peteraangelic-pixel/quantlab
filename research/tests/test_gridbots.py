"""Testy silnika repliki cBotów grid (gridbots) na barach syntetycznych.

Nie wymagają danych tickowych — CI-safe.
"""

import numpy as np
import pandas as pd
import pytest

from quantlab_research.gridbots import (
    INCA,
    MAYA_HIGH,
    MAYA_LOW,
    PIP,
    BotConfig,
    GridBot,
    run_bot,
    ticks_from_bar,
)


def make_m1(prices, start="2026-03-02 00:00", spread_range=0.0):
    """Bary M1 o zadanych zamknieciach (open=poprzednie close, high/low=+-0.01)."""
    idx = pd.date_range(start, periods=len(prices), freq="1min", tz="UTC")
    close = np.asarray(prices, dtype=float)
    open_ = np.concatenate([[close[0]], close[:-1]])
    high = np.maximum(open_, close) + 0.01
    low = np.minimum(open_, close) - 0.01
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close}, index=idx
    )


def flat_day(base=4000.0, n=1440):
    return make_m1([base] * n)


def test_ticks_from_bar_nearest_extreme_first():
    assert ticks_from_bar(10.0, 11.0, 8.0, 9.0) == (10.0, 11.0, 8.0, 9.0)
    assert ticks_from_bar(10.0, 14.0, 9.5, 13.0) == (10.0, 9.5, 14.0, 13.0)


def test_seed_momentum_direction_and_grid_sides():
    # wzrost w ostatniej godzinie przed 07:00 -> seed Buy
    n_pre = 7 * 60
    prices = [4000.0] * (n_pre - 60) + list(np.linspace(4000, 4010, 60))
    prices += [4010.0] * (22 * 60 - n_pre)  # do 22:00 -> flatten EOD zamyka seed
    m1 = make_m1(prices)
    res = run_bot(MAYA_LOW, m1)
    assert res.trades, "brak transakcji"
    first = res.trades[0]
    assert first["side"] == +1


def test_seed_momentum_down_seeds_sell():
    n_pre = 7 * 60
    prices = [4000.0] * (n_pre - 60) + list(np.linspace(4000, 3990, 60))
    prices += [3990.0] * (22 * 60 - n_pre)
    m1 = make_m1(prices)
    res = run_bot(MAYA_LOW, m1)
    assert res.trades, "brak transakcji"
    first = res.trades[0]
    assert first["side"] == -1


def test_limit_fill_price_realistic_vs_optimistic():
    cfg = BotConfig(
        name="t", seed_mode="buy_only", spacing_mode="fixed", fixed_step_pips=50.0,
        tp_pips=1000.0, grid_style="both", basket_tp_per_10k=1e9,
        basket_cut_per_10k=1e9, spread_usd=0.0,
    )
    from quantlab_research.gridbots import Pending

    bot_r = GridBot(BotConfig(**{**cfg.__dict__, "fill_mode": "realistic"}))
    bot_o = GridBot(BotConfig(**{**cfg.__dict__, "fill_mode": "optimistic"}))
    for bot in (bot_r, bot_o):
        bot.pendings.append(Pending(side=+1, units=10, price=3995.0, tp_pips=1000.0))
        # luka w dol: tick na 3990 (ask=bid przy spread 0)
        bot.on_tick(3990.0, pd.Timestamp("2026-03-02 08:00", tz="UTC"))
    assert bot_r.positions[0].entry == 3995.0  # po cenie limitu
    assert bot_o.positions[0].entry == 3990.0  # po cenie ticku (poslizg dodatni)


def test_tp_exit_price_modes():
    from quantlab_research.gridbots import Position

    for mode, expected in [("realistic", 4005.8), ("optimistic", 4010.0)]:
        cfg = BotConfig(
            name="t", seed_mode="buy_only", tp_pips=58.0, basket_tp_per_10k=1e9,
            basket_cut_per_10k=1e9, spread_usd=0.0, fill_mode=mode,
        )
        bot = GridBot(cfg)
        bot.positions.append(
            Position(side=+1, units=10, entry=4000.0, tp=4005.8, sl=None,
                     open_ts=pd.Timestamp("2026-03-02 08:00", tz="UTC"))
        )
        bot.on_tick(4010.0, pd.Timestamp("2026-03-02 08:01", tz="UTC"))
        assert not bot.positions
        assert bot.res.trades[0]["exit"] == pytest.approx(expected)


def test_basket_cut_flattens_and_stops_day():
    from quantlab_research.gridbots import Position

    cfg = BotConfig(
        name="t", seed_mode="buy_only", basket_tp_per_10k=1e9,
        basket_cut_per_10k=500.0, spread_usd=0.0, fill_mode="realistic",
    )
    bot = GridBot(cfg)
    bot.positions.append(
        Position(side=+1, units=100, entry=4000.0, tp=4100.0, sl=None,
                 open_ts=pd.Timestamp("2026-03-02 08:00", tz="UTC"))
    )
    # strata 100 oz * 6 USD = -600 <= -500 -> flatten
    bot.on_tick(3994.0, pd.Timestamp("2026-03-02 09:00", tz="UTC"))
    assert not bot.positions and bot.day_stopped
    assert bot.res.trades[0]["reason"] == "basket_cut"


def test_strict_mode_basket_only_on_close_tick():
    from quantlab_research.gridbots import Position

    cfg = BotConfig(
        name="t", seed_mode="buy_only", basket_tp_per_10k=1e9,
        basket_cut_per_10k=500.0, spread_usd=0.0, fill_mode="strict",
    )
    bot = GridBot(cfg)
    bot.positions.append(
        Position(side=+1, units=100, entry=4000.0, tp=4100.0, sl=None,
                 open_ts=pd.Timestamp("2026-03-02 08:00", tz="UTC"))
    )
    ts = pd.Timestamp("2026-03-02 09:00", tz="UTC")
    bot.on_tick(3994.0, ts, is_close_tick=False)
    assert bot.positions  # nie zamyka na ticku ekstremum
    bot.on_tick(3994.0, ts, is_close_tick=True)
    assert not bot.positions


def test_ladder_units_scale_with_balance():
    bot = GridBot(MAYA_HIGH, start_balance=10_000.0)
    assert bot.units_base() == 10
    assert [bot.ladder_units(k) for k in range(4)] == [10, 12, 14, 17]
    bot.balance = 100_000.0
    assert bot.units_base() == 100
    assert bot.ladder_units(1) == 120


def test_basket_thresholds_fixed_from_start_balance():
    bot = GridBot(MAYA_HIGH, start_balance=10_000.0)
    assert bot.basket_tp == pytest.approx(420.0)
    assert bot.basket_cut == pytest.approx(2160.0)
    bot.balance = 50_000.0  # progi sie nie zmieniaja
    assert bot.basket_tp == pytest.approx(420.0)


def test_grid_build_cap_total_volume():
    bot = GridBot(MAYA_HIGH, start_balance=10_000.0)
    from quantlab_research.gridbots import Position

    bot.positions.append(
        Position(side=-1, units=10, entry=4375.0, tp=4364.4, sl=None,
                 open_ts=pd.Timestamp("2026-01-02 07:00", tz="UTC"))
    )
    bot.build_grid(anchor=4375.0, step=9.9, bid=4375.0, seed_side=-1,
                   ts=pd.Timestamp("2026-01-02 07:00", tz="UTC"))
    # cap 1.4 lota: seed 10 + drabinka <= 140 oz
    total = 10 + sum(p.units for p in bot.pendings)
    assert total <= 140
    assert len(bot.pendings) == 9  # 5 buy + 4 sell jak w logu 02.01.2026


def test_inca_trend_grid_one_side_only():
    bot = GridBot(INCA, start_balance=10_000.0)
    bot.build_grid(anchor=4352.11, step=12.0, bid=4374.66, seed_side=+1,
                   ts=pd.Timestamp("2026-01-02 07:00", tz="UTC"))
    assert all(p.side == +1 for p in bot.pendings)
    prices = [p.price for p in bot.pendings]
    assert prices[0] == pytest.approx(4340.11)
    assert prices[1] == pytest.approx(4328.11)
    # dokladnie jak w logu Inca 02.01.2026
    vols = [p.units for p in bot.pendings]
    assert vols == [10, 12, 14, 17, 20, 24]
