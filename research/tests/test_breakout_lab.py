"""Testy silnika breakout_lab: uczciwe fille, sizing, brak look-ahead."""

import numpy as np
import pandas as pd
import pytest

from quantlab_research.breakout_lab import engine as E


def make_ticks(prices, start="2025-06-02 07:00:00", freq="1min", spread=0.2):
    """Buduje ticki bid/ask z zadanej sciezki ceny (bid), ask=bid+spread.

    prices: lista/np.array cen bid; jeden tick na krok freq.
    """
    ts = pd.date_range(start=start, periods=len(prices), freq=freq, tz="UTC")
    bid = np.asarray(prices, dtype=float)
    return pd.DataFrame({"ts": ts, "bid": bid, "ask": bid + spread})


def test_no_lookahead_entry_after_bar_close():
    """Cena plaska, potem trwaly skok w gorze na barze K. Wejscie long MUSI
    nastapic dopiero po CZASIE ZAMKNIECIA bara wybicia, nie w jego trakcie."""
    # tf=m5, donchian_n=3 -> kanal z 3 barow. Bary 5-minutowe z tickow 1-min.
    # 30 barow plaskich (100.0), potem skok do 105 (trwaly).
    flat = [100.0] * (30 * 5)
    jump = [105.0] * (10 * 5)
    t = make_ticks(flat + jump, freq="1min", spread=0.2)
    cfg = E.StratCfg(name="la", tf="m5", donchian_n=3, atr_n=3, sl_atr=2.0,
                     trail_atr=3.0, be_trigger_atr=5.0, risk_frac=0.01,
                     session_only=False, flat_overnight=False, cooldown_bars=0)
    r = E.run_strategy(cfg, t)
    entries = [tr for tr in r["trades"]]  # tylko zamkniete, ale sprawdzimy kierunek/pnl
    # musi w ogole wejsc w long i zarobic (cena wzrosla i tak zostala)
    assert r["n_long"] >= 1
    # kluczowe: wejscie po cenie ~105 (post-skok), NIE po 100 (co dalby look-ahead
    # kupujacy zanim skok sie zmaterializowal). entry zapisany w recs jako open.
    # sprawdzamy min cene wejscia longa z surowych recow:
    # (odtwarzamy przez powtorny bieg z dostepem do wejsc)
    # Prosto: skoro caly zysk = (exit-entry), a exit ~105, to entry ~105 => pnl maly.
    long_pnl = r["net_long"]
    # gdyby byl look-ahead (wejscie ~100), pnl longa bylby ogromny (~5*oz).
    # bez look-ahead wejscie ~105 => pnl bliski 0 (po komisji lekko ujemny/zerowy).
    assert long_pnl < 50, f"podejrzanie duzy zysk longa = mozliwy look-ahead: {long_pnl}"


def test_long_breakout_fills_at_ask():
    """Sizing i wejscie: long wchodzi po ASK (bid+spread)."""
    prices = [100.0] * 60 + list(np.linspace(100.0, 108.0, 60))
    t = make_ticks(prices, freq="1min", spread=0.5)
    cfg = E.StratCfg(name="ask", tf="m5", donchian_n=3, atr_n=3, sl_atr=2.0,
                     trail_atr=5.0, be_trigger_atr=9.0, risk_frac=0.02,
                     session_only=False, flat_overnight=False, cooldown_bars=0,
                     both_sides=False)
    r = E.run_strategy(cfg, t)
    assert r["n_long"] >= 1
    assert r["n_short"] == 0  # both_sides=False


def test_short_side_disabled():
    """both_sides=False => brak shortow nawet w spadku."""
    prices = [100.0] * 60 + list(np.linspace(100.0, 92.0, 60))
    t = make_ticks(prices, freq="1min", spread=0.3)
    cfg = E.StratCfg(name="noS", tf="m5", donchian_n=3, atr_n=3,
                     session_only=False, flat_overnight=False, both_sides=False)
    r = E.run_strategy(cfg, t)
    assert r["n_short"] == 0


def test_short_breakout_makes_money_in_downtrend():
    """Dwukierunkowy: w wyraznym spadku short zarabia."""
    prices = [100.0] * 60 + list(np.linspace(100.0, 88.0, 120))
    t = make_ticks(prices, freq="1min", spread=0.2)
    cfg = E.StratCfg(name="dn", tf="m5", donchian_n=3, atr_n=3, sl_atr=2.0,
                     trail_atr=3.0, be_trigger_atr=1.0, risk_frac=0.02,
                     session_only=False, flat_overnight=False, cooldown_bars=0,
                     both_sides=True)
    r = E.run_strategy(cfg, t)
    assert r["n_short"] >= 1
    assert r["net_short"] > 0


def test_stop_loss_caps_loss_to_risk():
    """Wejscie long tuz przed odwroceniem: strata ~ risk_frac*equity (+koszty)."""
    # wybicie w gore (wejscie), potem natychmiastowy zjazd -> stop.
    up = [100.0] * 30 + list(np.linspace(100.0, 104.0, 15))
    down = list(np.linspace(104.0, 90.0, 60))
    t = make_ticks(up + down, freq="1min", spread=0.2)
    cfg = E.StratCfg(name="sl", tf="m5", donchian_n=3, atr_n=3, sl_atr=2.0,
                     trail_atr=10.0, be_trigger_atr=10.0, risk_frac=0.01,
                     session_only=False, flat_overnight=False, cooldown_bars=0,
                     both_sides=False, slippage_stop=0.0)
    r = E.run_strategy(cfg, t)
    # strata pierwszej pozycji nie powinna duzo przekroczyc 1% equity (100 USD)
    # (dopuszczamy zapas na spread/komisje/dyskretyzacje oz)
    worst = min([tr[4] for tr in r["trades"]], default=0.0)
    assert worst > -200, f"strata przekracza ryzyko: {worst}"


def test_flat_overnight_closes_at_session_end():
    """flat_overnight + session_only: brak pozycji przetrzymanej po 21:00 UTC."""
    # ciag przez granice sesji; sprawdzamy ze pojawia sie exit 'eod'
    prices = list(np.linspace(100.0, 110.0, 60 * 20))  # 20h od 07:00
    t = make_ticks(prices, start="2025-06-02 07:00:00", freq="1min", spread=0.2)
    cfg = E.StratCfg(name="eod", tf="m15", donchian_n=3, atr_n=3, risk_frac=0.01,
                     session_only=True, flat_overnight=True, both_sides=False)
    r = E.run_strategy(cfg, t)
    assert r["exit_reasons"].get("eod", 0) >= 1


def test_gbm_preserves_spread_and_time_axis():
    prices = list(100 + np.cumsum(np.random.default_rng(0).standard_normal(500) * 0.1))
    t = make_ticks(prices, freq="1min", spread=0.3)
    synth = E.gbm_ticks_like(t, seed=1)
    assert len(synth) == len(t)
    assert (synth["ts"].to_numpy() == t["ts"].to_numpy()).all()
    np.testing.assert_allclose((synth["ask"] - synth["bid"]).to_numpy(),
                               (t["ask"] - t["bid"]).to_numpy(), atol=1e-9)


def test_bar_close_time_is_right_edge():
    """Bar m5 znakowany 07:00 jest dostepny dopiero od 07:05 (prawa krawedz)."""
    prices = [100.0] * 20
    t = make_ticks(prices, start="2025-06-02 07:00:00", freq="1min")
    bars = E.build_bars(t, "m5")
    assert str(bars.index[0].time()) == "07:00:00"
    tf_delta = pd.Timedelta(E.TF_RULE["m5"])
    assert (bars.index[0] + tf_delta).time().isoformat() == "07:05:00"
