"""Testy desku: bars, wskaźniki, ryzyko, broker, portfolio, desk end-to-end.

Zasada jak w test_backtest.py: dane syntetyczne o znanym z góry wyniku,
liczby w asercjach policzone ręcznie. Desk ma być deterministyczny i bez
look-ahead — są od tego dedykowane testy.
"""

from __future__ import annotations

import json
import math

import numpy as np
import polars as pl
import pytest

from quantlab_research.desk.bars import parse_timeframe, ticks_to_bars
from quantlab_research.desk.broker import PaperBroker
from quantlab_research.desk.desk import Desk, DeskConfig
from quantlab_research.desk.indicators import compute_indicators, last_valid, sma
from quantlab_research.desk.portfolio import max_drawdown, metrics, returns_from_equity
from quantlab_research.desk.risk import RiskLimits, RiskManager
from quantlab_research.desk.signals import SignalContext, make_strategy
from quantlab_research.desk.store import JsonlStore
from quantlab_research.desk.synthetic import generate_bars


# ---------------------------------------------------------------- bars
def _tick(ts: int, bid: float, ask: float, bv: float = 1.0, av: float = 1.0) -> dict:
    return {"recv_ts_ms": ts, "bid": bid, "ask": ask, "bid_vol": bv, "ask_vol": av}


def test_parse_timeframe() -> None:
    assert parse_timeframe("1m") == 60_000
    assert parse_timeframe("15m") == 900_000
    assert parse_timeframe("1h") == 3_600_000
    assert parse_timeframe("1d") == 86_400_000
    with pytest.raises(ValueError):
        parse_timeframe("7x")


def test_ticks_to_bars_ohlc() -> None:
    df = pl.DataFrame(
        [
            _tick(60_000, 9.0, 11.0),   # bar 1 (bucket 60_000): o=10 c=12 hi=12 lo=9
            _tick(90_000, 10.0, 12.0),
            _tick(119_000, 11.0, 13.0),
            _tick(130_000, 14.0, 16.0),  # bar 2 (bucket 120_000)
        ]
    )
    bars = ticks_to_bars(df, "1m", "TEST")
    assert len(bars) == 2
    r1 = bars.row(0, named=True)
    r2 = bars.row(1, named=True)
    assert r1["ts_ms"] == 60_000 and r2["ts_ms"] == 120_000
    # mids: (9+11)/2=10, (10+12)/2=11, (11+13)/2=12
    assert r1["open"] == pytest.approx(10.0)   # mid pierwszego ticka
    assert r1["close"] == pytest.approx(12.0)  # mid ostatniego
    assert r1["high"] == pytest.approx(12.0)
    assert r1["low"] == pytest.approx(10.0)
    assert r2["open"] == pytest.approx(15.0)
    assert r1["symbol"] == "TEST"
    assert r1["ticks"] == 3


def test_ticks_to_bars_gap_produces_no_bar() -> None:
    """Brak ticków w buckecie = brak świecy (nic nie wymyślamy)."""
    df = pl.DataFrame([_tick(60_000, 9.0, 11.0), _tick(180_000, 9.0, 11.0)])
    bars = ticks_to_bars(df, "1m", "TEST")
    assert [r[0] for r in bars.iter_rows()] == [60_000, 180_000]


# ------------------------------------------------------------ indicators
def test_sma_matches_manual() -> None:
    x = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    out = sma(x, 3)
    assert np.isnan(out[0]) and np.isnan(out[1])
    assert out[2] == pytest.approx(2.0)
    assert out[4] == pytest.approx(4.0)


def test_last_valid_nan_default() -> None:
    arr = np.array([np.nan, np.nan])
    assert math.isnan(last_valid(arr))
    assert last_valid(np.array([np.nan, 7.0])) == pytest.approx(7.0)


def test_compute_indicators_warmup_is_nan() -> None:
    bars = generate_bars(n=60, seed=3)
    ind = compute_indicators(bars)
    # RSI(14) wymaga 14+ świec — wcześniejsze wartości muszą być NaN
    rsi = ind["rsi"]
    assert math.isnan(rsi[0])
    assert np.isfinite(rsi).any()
    # donchian przesunięty o 1: pierwszy bar zawsze NaN
    assert math.isnan(ind["donchian_upper"][0])
    # kanał na barze i musi równać max(high) z okna [i-20, i-1]
    h = bars["high"].to_numpy()
    i = 40
    assert ind["donchian_upper"][i] == pytest.approx(np.max(h[i - 19 : i]))


# ---------------------------------------------------------------- risk
def test_risk_clamps_weight() -> None:
    rm = RiskManager(RiskLimits(max_position_pct=0.5), 10_000.0)
    rd = rm.check(1.5, price=100.0, ts_ms=0, position=0.0, equity=10_000.0)
    assert rd.allowed and rd.clamped_weight == pytest.approx(0.5)
    # 0.5 * 10_000 / 100 = 50 jednostek
    assert rd.clamped_weight * 10_000.0 / 100.0 == pytest.approx(50.0)


def test_risk_daily_loss_trips_kill() -> None:
    rm = RiskManager(RiskLimits(max_daily_loss_pct=0.05), 10_000.0)
    rm.roll_day(0, 10_000.0)
    rd = rm.check(0.5, price=100.0, ts_ms=1_000, position=0.0, equity=9_400.0)
    assert not rd.allowed
    assert "dzienna" in rd.reason or "KILL" in rd.reason.upper()
    assert rm.limits.kill_switch
    # po tripie każda kolejna decyzja zablokowana
    rd2 = rm.check(0.0, price=100.0, ts_ms=2_000, position=10.0, equity=9_400.0)
    assert not rd2.allowed


def test_risk_drawdown_trips() -> None:
    rm = RiskManager(RiskLimits(max_drawdown_pct=0.10, max_daily_loss_pct=0.9), 10_000.0)
    rm.roll_day(0, 10_000.0)
    rm.peak_equity = 11_000.0
    rd = rm.check(0.5, price=100.0, ts_ms=1_000, position=0.0, equity=9_800.0)
    assert not rd.allowed  # dd (11_000-9_800)/11_000 = 10.9% >= 10%
    assert rm.limits.kill_switch


def test_risk_orders_per_hour() -> None:
    rm = RiskManager(RiskLimits(max_orders_per_hour=3, max_position_pct=0.9), 10_000.0)
    rm.roll_day(0, 10_000.0)
    for i in range(3):
        rd = rm.check(0.3, price=100.0, ts_ms=i * 1_000, position=0.0, equity=10_000.0)
        assert rd.allowed
    rd = rm.check(0.3, price=100.0, ts_ms=4_000, position=0.0, equity=10_000.0)
    assert not rd.allowed and "limit" in rd.reason


# --------------------------------------------------------------- broker
def test_broker_fill_adverse_and_fees() -> None:
    b = PaperBroker(starting_cash=10_000.0, fee_rate=0.001, slippage=0.0002)
    fill = b.market_order("TEST", 10.0, price=100.0, ts_ms=0)
    assert fill.side == "buy"
    assert fill.price == pytest.approx(100.0 * 1.0002)  # kupno niekorzystne
    assert fill.fee == pytest.approx(fill.qty * fill.price * 0.001)
    assert b.position("TEST") == pytest.approx(10.0)

    fill2 = b.market_order("TEST", 0.0, price=100.0, ts_ms=1)
    assert fill2.side == "sell"
    assert fill2.price == pytest.approx(100.0 * (1 - 0.0002))
    assert b.position("TEST") == pytest.approx(0.0)
    # łączna strata = koszty (prowizje + poślizg), bez zmiany ceny
    assert b.cash < 10_000.0
    assert b.equity({"TEST": 100.0}) == pytest.approx(b.cash)


def test_broker_short_position_equity() -> None:
    b = PaperBroker(starting_cash=1_000.0, fee_rate=0.0, slippage=0.0)
    b.market_order("T", -5.0, price=100.0, ts_ms=0)
    assert b.position("T") == pytest.approx(-5.0)
    # short 5 @100 → cash 1500; cena 90 → zysk 50; equity = 1500 - 450 = 1050
    assert b.equity({"T": 90.0}) == pytest.approx(1_050.0)


# ------------------------------------------------------------ portfolio
def test_max_drawdown_known_series() -> None:
    eq = np.array([100.0, 120.0, 90.0, 110.0])
    assert max_drawdown(eq) == pytest.approx((120.0 - 90.0) / 120.0)


def test_metrics_sane() -> None:
    eq = 10_000.0 * np.exp(np.cumsum(np.random.default_rng(0).normal(0, 0.01, 500)))
    r = returns_from_equity(eq)
    m = metrics(r, periods_per_year=252)
    assert -100 < m["sharpe"] < 100
    assert 0 <= m["max_drawdown"] <= 1
    assert m["win_rate"] >= 0


# ----------------------------------------------------------------- desk
def test_desk_deterministic() -> None:
    bars = generate_bars(n=300, seed=5)
    a = Desk(DeskConfig(strategy="rsi")).run(bars)
    b = Desk(DeskConfig(strategy="rsi")).run(bars)
    assert a["final_equity"] == b["final_equity"]
    assert a["n_fills"] == b["n_fills"]


def test_desk_warmup_no_instant_trade() -> None:
    """RSI nie może handlować przed ukończeniem rozgrzewki (bug last_valid=0)."""
    bars = generate_bars(n=40, seed=5)
    d = Desk(DeskConfig(strategy="rsi"))
    d.run(bars)
    for f in d.broker.fills:
        bar_index = (f.ts_ms - bars["ts_ms"][0]) // 60_000
        assert bar_index >= 14  # RSI(14): wcześniej brak wartości → brak sygnału


def test_desk_kill_flattens_and_blocks() -> None:
    bars = generate_bars(n=400, seed=5)
    d = Desk(
        DeskConfig(
            strategy="dual_ema",
            risk=RiskLimits(max_drawdown_pct=0.001, max_daily_loss_pct=1.0),
        )
    )
    d.run(bars)
    assert d.risk.limits.kill_switch
    assert d.broker.position(d.config.symbol) == pytest.approx(0.0)  # spłaszczone
    # resume + kolejny bar nie jest już möglich przez run(); sprawdzamy API
    d.resume()
    assert not d.risk.limits.kill_switch


def test_desk_snapshot_json_clean() -> None:
    bars = generate_bars(n=200, seed=5)
    d = Desk(DeskConfig(strategy="vote"))
    d.run(bars)
    txt = json.dumps(d.snapshot(tail=100))
    assert "NaN" not in txt  # dashboard/JS musi to sparsować


def test_desk_jsonl_store(tmp_path) -> None:
    path = tmp_path / "decisions.jsonl"
    bars = generate_bars(n=120, seed=5)
    d = Desk(DeskConfig(strategy="rsi"), store=JsonlStore(path))
    d.run(bars)
    lines = path.read_text().strip().splitlines()
    assert len(lines) == len(d.decisions)
    rec = json.loads(lines[-1])
    assert {"ts_ms", "signal_weight", "allowed", "equity"} <= set(rec)


def test_desk_set_risk_unknown_raises() -> None:
    d = Desk(DeskConfig(strategy="rsi"))
    with pytest.raises(ValueError):
        d.set_risk("nie_ma_takiego", 1.0)


def test_make_strategy_unknown_raises() -> None:
    with pytest.raises(ValueError):
        make_strategy("magical_ai")


def test_signal_context_warmup_none() -> None:
    """ctx.last zwraca NaN przy rozgrzewce → strategia rsi daje 'bez zmiany'."""
    from quantlab_research.desk.signals import rsi_mean_reversion

    bars = generate_bars(n=10, seed=5)
    ind = compute_indicators(bars)
    ctx = SignalContext(
        ts_ms=0,
        symbol="T",
        price=100.0,
        bars=bars,
        ind=ind,
    )
    assert math.isnan(ctx.last("rsi"))
    sig = rsi_mean_reversion()(ctx)
    assert sig.target_weight is None


def test_desk_no_lookahead_run_equals_incremental() -> None:
    """Wynik run() (precompute) == pętla on_bar bar po barze (live mode).

    Gwarancja, że wskaźniki w trybie live są dokładnie te same co w
    backteście — identyczne liczby w identycznych miejscach.
    """
    bars = generate_bars(n=150, seed=5)
    a = Desk(DeskConfig(strategy="donchian", starting_cash=5_000.0))
    a.run(bars)
    b = Desk(DeskConfig(strategy="donchian", starting_cash=5_000.0))
    for row in bars.to_dicts():
        b.on_bar(row)
    assert a.summary()["final_equity"] == pytest.approx(b.summary()["final_equity"])
    assert len(a.decisions) == len(b.decisions)
    for da, db in zip(a.decisions, b.decisions):
        assert da["equity"] == pytest.approx(db["equity"])
