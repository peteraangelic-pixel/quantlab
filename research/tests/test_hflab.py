"""Testy HF Microstructure Lab: mikrostruktura, maker-only, pętla uczenia.

Odzwierciedla protokół z DECISIONS.md:
- OFI liczone dokładnie (formuła z artykułu @Naiivy9),
- MakerBroker wypełnia TYLKO przy przebiciu limitu (fill bar później),
- walk-forward: parametry z treningu, metryki OOS, DSR z prób,
- strategia bez edge'u (OFI = szum) MUSI być odrzucona (DSR niski).
"""

from __future__ import annotations

import json
import math

import numpy as np
import polars as pl
import pytest

from quantlab_research.desk.bars import ticks_to_bars
from quantlab_research.desk.desk import Desk, DeskConfig
from quantlab_research.desk.learning import (
    ExperimentStore,
    _norm_cdf,
    _norm_ppf,
    deflated_sharpe,
    retrain,
    walk_forward,
)
from quantlab_research.desk.maker import MakerBroker
from quantlab_research.desk.microstructure import (
    compute_micro_features,
    micro_edge_summary,
    ofi_mean_reversion,
)
from quantlab_research.desk.signals import Signal, SignalContext
from quantlab_research.desk.synthetic import generate_ticks


# ------------------------------------------------------- mikrostruktura
def _tick(ts, bid, ask, bv, av):
    return {"recv_ts_ms": ts, "bid": bid, "ask": ask, "bid_vol": bv, "ask_vol": av}


def test_ofi_formula_exact() -> None:
    from quantlab_research.desk.microstructure import order_flow_imbalance

    assert order_flow_imbalance(10, 10) == pytest.approx(0.0)
    assert order_flow_imbalance(15, 5) == pytest.approx(0.5)
    assert order_flow_imbalance(2, 6) == pytest.approx(-0.5)
    assert order_flow_imbalance(0, 0) == 0.0


def test_micro_features_known_values() -> None:
    ticks = pl.DataFrame(
        [
            _tick(60_000, 9.0, 11.0, 8.0, 2.0),   # OFI = +0.6, spread 20% → 2000bp
            _tick(90_000, 10.0, 12.0, 3.0, 7.0),  # OFI = -0.4
            _tick(120_000, 20.0, 20.5, 1.0, 1.0), # bar 2
        ]
    )
    feats = compute_micro_features(ticks, "1m")
    assert len(feats) == 2
    r1 = feats.row(0, named=True)
    r2 = feats.row(1, named=True)
    # bar 1: ostatni tick OFI=(3-7)/(3+7)=-0.4; średnia (0.6-0.4)/2=0.1
    assert r1["ofi_last"] == pytest.approx(-0.4)
    assert r1["ofi_mean"] == pytest.approx(0.1)
    # spread bp: tick1 = 2/10=2000, tick2 = 2/11≈1818.2; mediana 2 wartości = średnia
    assert r1["spread_bp"] == pytest.approx((2000.0 + 10000 * 2 / 11) / 2)
    assert r2["spread_bp"] == pytest.approx(10000 * 0.5 / 20.25, rel=1e-3)
    assert r1["ticks"] == 2 and r2["ticks"] == 1
    assert r2["mid_close"] == pytest.approx(20.25)


def test_ofi_strategy_votes() -> None:
    ticks = pl.DataFrame(
        [
            _tick(60_000, 9.0, 11.0, 9.0, 1.0),   # ofi_last=+0.8 → long przy enter 0.5
            _tick(120_000, 9.0, 11.0, 1.0, 9.0),  # ofi_last=-0.8 → short
        ]
    )
    feats = compute_micro_features(ticks, "1m")
    strat = ofi_mean_reversion(feats, enter=0.5, weight=0.5)
    ind = {"rsi": np.array([50.0])}
    ctx = SignalContext(ts_ms=60_000, symbol="T", price=10.0, bars=feats, ind=ind)
    s = strat(ctx)
    assert s.target_weight == pytest.approx(0.5) and "OFI" in s.reason
    ctx2 = SignalContext(ts_ms=120_000, symbol="T", price=10.0, bars=feats, ind=ind)
    s2 = strat(ctx2)
    assert s2.target_weight == pytest.approx(-0.5)
    # bucket bez cechy → brak zmiany (desk na świecach 1:1 z feature frame)
    ctx3 = SignalContext(ts_ms=999_999_999, symbol="T", price=10.0, bars=feats, ind=ind)
    assert strat(ctx3).target_weight is None
    with pytest.raises(ValueError):
        ofi_mean_reversion(feats, enter=1.5)


def test_micro_edge_summary_sane() -> None:
    ticks = generate_ticks(n=5_000, seed=3)
    feats = compute_micro_features(ticks, "1m")
    s = micro_edge_summary(feats)
    assert s["n_bars"] > 50
    assert -1 <= s["ofi_mean"] <= 1
    assert 0 <= s["share_extreme"] <= 1


# ---------------------------------------------------------- maker-only
def _bar(ts, open_, high, low, close):
    return {"ts_ms": ts, "symbol": "T", "open": open_, "high": high,
            "low": low, "close": close, "volume": 0.0, "ticks": 0}


def test_maker_fill_only_on_cross() -> None:
    b = MakerBroker(starting_cash=10_000.0, maker_fee_rate=0.0002, offset=0.0001,
                    ttl_bars=3)
    fill = b.market_order("T", 10.0, price=100.0, ts_ms=0)
    assert fill is None                     # nic nie wypełnione od razu
    assert len(b.pending) == 1
    assert b.pending[0].limit_price == pytest.approx(100.0 * (1 - 0.0001))

    # świeca NIE dochodzi do limitu (low 99.995 > limit 99.99) → czeka
    made = b.on_bar_close(_bar(60_000, 99.9995, 100.005, 99.9995, 99.998))
    assert made == [] and len(b.pending) == 1
    # świeca przebija limit (low 99.9 <= 99.99) → fill po cenie limit
    made = b.on_bar_close(_bar(120_000, 99.95, 100.0, 99.9, 99.95))
    assert len(made) == 1
    f = made[0]
    assert f.side == "buy" and f.qty == pytest.approx(10.0)
    assert f.price == pytest.approx(100.0 * (1 - 0.0001))
    assert f.fee == pytest.approx(10 * f.price * 0.0002)
    assert b.position("T") == pytest.approx(10.0)


def test_maker_ttl_and_sell_cross() -> None:
    # offset 1%: buy limit 99.0; świece nie schodzą poniżej 99.5 → TTL wygasa
    b = MakerBroker(starting_cash=10_000.0, ttl_bars=2, offset=0.01)
    b.market_order("T", 5.0, price=100.0, ts_ms=0)
    b.on_bar_close(_bar(60_000, 100, 100.5, 99.9, 100.2))   # bars_seen → 0→? low 99.9>99.0 brak fill
    assert len(b.pending) == 1  # ttl=2, bars_seen=0 → czeka dalej? low 99.9 > 99.0 brak fill
    b.on_bar_close(_bar(120_000, 100, 100.5, 99.9, 100.2))  # bars_seen=1 → ttl 2 → cancel po inkremencie? sprawdza bars_seen+1>=ttl
    assert len(b.pending) == 0 and b.cancelled == 1 and b.position("T") == 0.0

    b2 = MakerBroker(starting_cash=10_000.0, offset=0.0)
    b2.market_order("T", -5.0, price=100.0, ts_ms=0)         # sell limit 100
    made = b2.on_bar_close(_bar(60_000, 100, 100.3, 99.9, 100.2))  # high >= 100 → fill
    assert made[0].side == "sell" and b2.position("T") == pytest.approx(-5.0)


def test_maker_flatten_is_taker_instant() -> None:
    b = MakerBroker(starting_cash=10_000.0, offset=0.0001)
    b.market_order("T", 10.0, price=100.0, ts_ms=0)
    b.on_bar_close(_bar(60_000, 100.0, 100.01, 99.99, 100.0))  # fill (low 99.99 <= 99.99)
    assert b.position("T") == pytest.approx(10.0)
    f = b.flatten("T", price=101.0, ts_ms=120_000)  # kill: NATYCHMIAST takerem
    assert f is not None and f.side == "sell"
    assert b.position("T") == 0.0 and len(b.pending) == 0
    # fee taker (domyślnie 0.001), nie maker
    assert f.fee == pytest.approx(abs(f.qty) * f.price * 0.001)


def test_desk_with_maker_broker_end_to_end() -> None:
    """Desk + MakerBroker przez wstrzykiwanie brokera: fill po limicie."""
    from quantlab_research.desk.synthetic import generate_bars

    bars = generate_bars(n=300, seed=5)
    d = Desk(
        DeskConfig(strategy="rsi", fee_rate=0.0002),
        broker=MakerBroker(starting_cash=10_000.0, maker_fee_rate=0.0002),
    )
    s = d.run(bars)
    for f in d.broker.fills:
        assert f.fee > 0
        assert f.price > 0
    assert s["n_bars"] == 300


# ------------------------------------------------------ pętla uczenia
def test_normal_cdf_ppf_roundtrip() -> None:
    for p in (0.01, 0.5, 0.975, 0.999):
        assert _norm_cdf(_norm_ppf(p)) == pytest.approx(p, abs=1e-6)
    assert _norm_ppf(0.975) == pytest.approx(1.959964, abs=1e-4)


def test_deflated_sharpe_monotonic_in_trials() -> None:
    rng = np.random.default_rng(7)
    r = rng.normal(0.0003, 0.002, 1_000)  # wyraźny dodatni edge
    few = deflated_sharpe(r, [2.0], 365 * 1440)
    many = deflated_sharpe(r, [2.0] * 50, 365 * 1440)
    assert few["dsr"] is not None and many["dsr"] is not None
    assert many["dsr"] <= few["dsr"] + 1e-9   # więcej prób → surowsza korekta
    # strategia PRZEGRANA → DSR niski
    bad = deflated_sharpe(-r, [2.0], 365 * 1440)
    assert bad["dsr"] < 0.5
    # za mało próbek → odmowa
    assert deflated_sharpe(r[:5], [1.0])["reason"] is not None


def _factory(params):
    """Strategia testowa: zawsze long przy weight=params['weight']."""
    def strat(ctx: SignalContext) -> Signal:
        return Signal(params["weight"], f"test long {params['weight']}")
    return strat


def test_walk_forward_deterministic_and_registry(tmp_path) -> None:
    from quantlab_research.desk.synthetic import generate_bars

    bars = generate_bars(n=600, seed=5)
    grid = [{"weight": 0.2}, {"weight": 0.5}, {"weight": 0.8}]
    reg = ExperimentStore(tmp_path / "experiments.jsonl")
    s1 = walk_forward(bars, _factory, grid, k_folds=3, registry=reg,
                      tags={"strategy": "test_long"})
    s2 = walk_forward(bars, _factory, grid, k_folds=3, registry=None)
    assert s1["oos_returns_n"] == s2["oos_returns_n"] > 0
    assert s1["records"][0]["best_params"] == s2["records"][0]["best_params"]
    assert s1["oos_total_pnl"] == pytest.approx(s2["oos_total_pnl"])
    assert s1["dsr"]["n_trials"] == len(grid)
    recs = reg.all()
    assert len([r for r in recs if r.get("kind") is None]) == 3
    assert len([r for r in recs if r.get("kind") == "walk_forward_summary"]) == 1
    assert json.dumps(s1["records"][0])  # json-safe


def test_retrain_picks_best_oos(tmp_path) -> None:
    from quantlab_research.desk.synthetic import generate_bars

    bars = generate_bars(n=600, seed=5)
    reg = ExperimentStore(tmp_path / "experiments.jsonl")
    walk_forward(bars, _factory, [{"weight": 0.2}, {"weight": 0.8}],
                 k_folds=3, registry=reg, tags={"strategy": "test_long"})
    best = retrain(reg.path, tmp_path / "best_config.json")
    assert best["params"]["weight"] in (0.2, 0.8)
    assert best["folds"] >= 1 and best["candidates"] >= 1
    saved = json.loads((tmp_path / "best_config.json").read_text())
    assert saved == best
