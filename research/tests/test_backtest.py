"""Testy księgowości PnL backtestera — kryterium wyjścia Etapu 1.

Wszystkie na syntetycznych tickach o znanym z góry wyniku; liczby w
asercjach są policzone ręcznie w komentarzach.
"""

import pytest

from quantlab_research.backtest import ExecParams, InstrumentSpec, Strategy, run
from quantlab_research.strategies import buy_and_hold, random_flipper

# Kontrakt 1:1 i prowizja 0.5/stronę — łatwe rachunki ręczne.
SPEC = InstrumentSpec("TEST", contract_size=1.0, commission_per_lot_side=0.5)
E0 = ExecParams(latency_ms=0, slippage=0.0)


def t(ts: int, bid: float, ask: float) -> dict:
    return {"recv_ts_ms": ts, "bid": bid, "ask": ask, "symbol": "TEST"}


def scripted(orders: dict[int, float]) -> Strategy:
    """Strategia-skrypt: docelowa pozycja wg recv_ts_ms."""

    def s(tick: dict, position: float) -> float | None:
        return orders.get(tick["recv_ts_ms"])

    return s


def test_long_round_trip_pnl():
    # Kupno @ask 101 (tick 1), zamknięcie @bid 102 (tick 3):
    # net = (102 - 101) - 2*0.5 prowizji = 0.
    ticks = [t(0, 100, 101), t(1, 100, 101), t(2, 102, 103), t(3, 102, 103)]
    r = run(ticks, scripted({0: 1.0, 2: 0.0}), SPEC, E0)
    assert r.summary["net_pnl"] == pytest.approx(0.0)
    assert r.summary["commission"] == pytest.approx(1.0)
    assert r.fills["price"].to_list() == [101.0, 102.0]
    # PnL mid-to-mid: 102.5 - 100.5 = 2.0.
    assert r.summary["gross_pnl"] == pytest.approx(2.0)


def test_short_round_trip_pnl():
    # Sprzedaż @bid 100 (tick 1), odkup @ask 103 (tick 3):
    # net = (100 - 103) - 1.0 = -4.
    ticks = [t(0, 100, 101), t(1, 100, 101), t(2, 102, 103), t(3, 102, 103)]
    r = run(ticks, scripted({0: -1.0, 2: 0.0}), SPEC, E0)
    assert r.summary["net_pnl"] == pytest.approx(-4.0)


def test_never_fills_on_seen_tick():
    # Nawet z latencją 0 wypełnienie następuje na KOLEJNYM ticku —
    # strategia nie handluje po cenie, którą właśnie zobaczyła.
    ticks = [t(0, 100, 101), t(1, 200, 201)]
    r = run(ticks, scripted({0: 1.0}), SPEC, E0, force_close=False)
    assert r.fills["ts_ms"].to_list() == [1]
    assert r.fills["price"].to_list() == [201.0]


def test_latency_delays_fill():
    # Zlecenie z ticka 0, latencja 100 ms → wypełnienie dopiero na
    # pierwszym ticku o ts >= 100 (nie na 99).
    ticks = [t(0, 100, 101), t(50, 100, 101), t(99, 100, 101), t(100, 105, 106)]
    r = run(ticks, scripted({0: 1.0}), SPEC, ExecParams(latency_ms=100), force_close=False)
    assert r.fills["ts_ms"].to_list() == [100]
    assert r.fills["price"].to_list() == [106.0]


def test_slippage_always_adverse():
    ticks = [t(0, 100, 101), t(1, 100, 101), t(2, 100, 101), t(3, 100, 101)]
    ep = ExecParams(latency_ms=0, slippage=0.25)
    r = run(ticks, scripted({0: 1.0, 2: 0.0}), SPEC, ep)
    # Kupno: 101 + 0.25; sprzedaż: 100 - 0.25.
    assert r.fills["price"].to_list() == [101.25, 99.75]


def test_equity_marks_liquidation_side():
    # Po kupnie @101 long jest wyceniany po bid 100:
    # equity = -101 (cash) - 0.5 (prowizja) + 100 (bid) = -1.5.
    ticks = [t(0, 100, 101), t(1, 100, 101)]
    r = run(ticks, scripted({0: 1.0}), SPEC, E0, force_close=False)
    assert r.equity["equity"].to_list()[-1] == pytest.approx(-1.5)


def test_partial_reduce_accounting():
    # Kupno 2 lotów @101, redukcja do 1 lota @bid 105, wycena po bid 105:
    # zrealizowane +4, niezrealizowane +4, prowizje 3 loty * 0.5 = 1.5
    # → equity = 6.5.
    ticks = [t(0, 100, 101), t(1, 100, 101), t(2, 105, 106), t(3, 105, 106)]
    r = run(ticks, scripted({0: 2.0, 2: 1.0}), SPEC, E0, force_close=False)
    assert r.equity["equity"].to_list()[-1] == pytest.approx(6.5)


def test_force_close_at_end():
    # Silnik domyka pozycję na ostatnim ticku po bid.
    ticks = [t(0, 100, 101), t(1, 100, 101), t(2, 104, 105)]
    r = run(ticks, scripted({0: 1.0}), SPEC, E0, force_close=True)
    assert r.fills["lots"].to_list() == [1.0, -1.0]
    assert r.fills["price"].to_list()[-1] == 104.0
    # net = 104 - 101 - 1.0 = 2.0
    assert r.summary["net_pnl"] == pytest.approx(2.0)


def test_cancel_replace_pending_order():
    # Decyzja z ticka 10 (target -1) zastępuje niewykonaną z ticka 0
    # (target +1): jedyne wypełnienie to sprzedaż.
    ticks = [t(0, 100, 101), t(10, 100, 101), t(120, 100, 101), t(130, 100, 101)]
    r = run(
        ticks,
        scripted({0: 1.0, 10: -1.0}),
        SPEC,
        ExecParams(latency_ms=100),
        force_close=False,
    )
    assert r.fills["lots"].to_list() == [-1.0]


def test_powrot_do_biezacej_pozycji_anuluje_zlecenie_w_locie():
    # Strategia zleca +1 (tick 0), po czym na ticku 10 wraca do bieżącej
    # pozycji (0) — to jest anulowanie, nie brak decyzji. Bez tego zlecenie
    # z ticka 0 wypełniało się mimo zmiany zdania (zawyżony obrót i koszty).
    ticks = [t(0, 100, 101), t(10, 100, 101), t(120, 100, 101), t(130, 100, 101)]
    r = run(
        ticks,
        scripted({0: 1.0, 10: 0.0}),
        SPEC,
        ExecParams(latency_ms=100),
        force_close=False,
    )
    assert r.fills["lots"].to_list() == []
    assert r.summary["n_fills"] == 0
    assert r.summary["commission"] == 0.0


def test_anulowanie_nie_blokuje_pozniejszej_decyzji():
    # Po anulowaniu strategia musi móc wejść ponownie (zegar latencji
    # liczony od NOWEJ decyzji, nie od anulowanej).
    ticks = [t(0, 100, 101), t(10, 100, 101), t(20, 100, 101), t(130, 100, 101)]
    r = run(
        ticks,
        scripted({0: 1.0, 10: 0.0, 20: 1.0}),
        SPEC,
        ExecParams(latency_ms=100),
        force_close=False,
    )
    assert r.fills["lots"].to_list() == [1.0]
    assert r.fills["ts_ms"].to_list() == [130]


def test_reissuing_same_target_does_not_reset_latency():
    # Strategia powtarzająca ten sam cel co tick (jak buy&hold przed
    # wypełnieniem) nie może w nieskończoność odsuwać wypełnienia.
    ticks = [t(i * 10, 100, 101) for i in range(30)]
    r = run(
        ticks,
        buy_and_hold(1.0),
        SPEC,
        ExecParams(latency_ms=100),
        force_close=False,
    )
    assert r.fills["ts_ms"].to_list() == [100]


def test_incomplete_book_is_skipped():
    # Dopóki księga nie ma obu stron, strategia nie jest wołana.
    calls: list[int] = []

    def counting(tick: dict, position: float) -> float | None:
        calls.append(tick["recv_ts_ms"])
        return None

    ticks = [
        {"recv_ts_ms": 0, "bid": 100.0, "ask": None},
        {"recv_ts_ms": 1, "bid": None, "ask": 101.0},
        {"recv_ts_ms": 2, "bid": 100.0, "ask": None},
    ]
    r = run(ticks, counting, SPEC, E0)
    assert calls == [1, 2]  # od ticka 1 księga jest kompletna
    assert r.summary["n_fills"] == 0


def test_random_strategy_loses_exactly_costs():
    # KRYTERIUM WYJŚCIA ETAPU 1: przy stałym mid strategia losowa musi
    # stracić DOKŁADNIE koszty (spread + prowizja + poślizg), czyli
    # gross_pnl (PnL mid-to-mid) == 0 co do centa.
    ticks = [t(i, 100.00, 100.02) for i in range(5_000)]
    ep = ExecParams(latency_ms=0, slippage=0.01)
    r = run(ticks, random_flipper(lots=1.0, flip_prob=0.05, seed=42), SPEC, ep)
    assert r.summary["n_fills"] > 50  # test ma coś mierzyć
    assert r.summary["gross_pnl"] == pytest.approx(0.0, abs=1e-9)
    assert r.summary["net_pnl"] == pytest.approx(
        -(r.summary["commission"] + r.summary["spread_cost"] + r.summary["slippage_cost"])
    )
    assert r.summary["net_pnl"] < 0


def test_record_false_gives_identical_summary():
    # Tani tryb masowych ewaluacji: summary identyczne, DataFrame'y puste.
    ticks = [t(i, 100.00 + (i % 9) * 0.01, 100.02 + (i % 9) * 0.01) for i in range(3_000)]
    ep = ExecParams(latency_ms=100, slippage=0.01)
    strat = lambda: random_flipper(lots=1.0, flip_prob=0.05, seed=13)  # noqa: E731
    full = run(ticks, strat(), SPEC, ep)
    lean = run(ticks, strat(), SPEC, ep, record=False)
    assert lean.summary == full.summary
    assert len(lean.fills) == 0 and len(lean.equity) == 0
    assert len(full.fills) == full.summary["n_fills"]


def test_buy_and_hold_reproduces_price_move():
    # KRYTERIUM WYJŚCIA ETAPU 1: buy&hold = ruch ceny minus spread i prowizja.
    # Kupno @ask 100.02 (tick 1), force_close @bid 102 (ostatni tick):
    # net = 102 - 100.02 - 1.0 = 0.98.
    ticks = [t(0, 100, 100.02), t(1, 100, 100.02), t(2, 101, 101.02), t(3, 102, 102.02)]
    r = run(ticks, buy_and_hold(1.0), SPEC, E0)
    assert r.summary["net_pnl"] == pytest.approx(0.98)
