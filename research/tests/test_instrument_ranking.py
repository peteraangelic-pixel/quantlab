"""Testy rankingu instrumentów (koszt RT z ticków + score) — bez plików
historii (annual_vol_table to integracja; tu wstrzykujemy ramki)."""

import polars as pl

from quantlab_research import instrument_ranking as ir


def _ticks(symbol: str, mid: float, spread: float, n: int) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": [symbol] * n,
            "recv_ts_ms": list(range(n)),
            "bid": [mid - spread / 2] * n,
            "ask": [mid + spread / 2] * n,
        }
    )


def test_rt_cost_liczy_spread_i_prowizje():
    ticks = _ticks("XAUUSD", mid=2000.0, spread=0.2, n=10)
    out = ir.rt_cost_from_ticks(ticks).to_dicts()[0]
    assert abs(out["spread_ret_rt"] - 0.2 / 2000.0) < 1e-15
    # Pepperstone Razor: 2 × 3.5 USD / (100 oz × 2000) = 3.5e-5
    assert abs(out["commission_ret_rt"] - 3.5e-5) < 1e-15
    assert abs(out["cost_rt_ret"] - (1e-4 + 3.5e-5)) < 1e-15
    assert out["zero_spread_share"] == 0.0


def test_rt_cost_symbol_spoza_specs_dostaje_null():
    out = ir.rt_cost_from_ticks(_ticks("NOWY", 100.0, 0.1, 5)).to_dicts()[0]
    assert out["commission_ret_rt"] is None and out["cost_rt_ret"] is None


def test_ranking_score_i_flagi():
    costs = ir.rt_cost_from_ticks(
        pl.concat(
            [
                _ticks("XAUUSD", 2000.0, 0.2, 2000),  # tani, wiarygodny
                _ticks("NAS100", 20000.0, 20.0, 2000),  # drogi (0.1% RT)
                _ticks("EURUSD", 1.1, 0.0, 2000),  # demo — flaga
                _ticks("BTCUSD", 100000.0, 15.0, 5),  # za mało ticków
            ]
        )
    )
    vols = pl.DataFrame(
        {
            "symbol": ["XAUUSD", "NAS100", "EURUSD", "BTCUSD", "US500"],
            "ann_vol_pct": [15.0, 23.1, 8.0, 57.7, 18.8],
        }
    )
    table = ir.ranking(costs, vols)
    d = {r["symbol"]: r for r in table.to_dicts()}

    assert d["EURUSD"]["score_dvol_per_cost"] is None and "demo" in d["EURUSD"]["uwaga"]
    assert d["BTCUSD"]["score_dvol_per_cost"] is None and "za mało ticków" in d["BTCUSD"]["uwaga"]
    assert d["US500"]["score_dvol_per_cost"] is None  # brak ticków w ogóle
    # złoto: więcej sigmy za jednostkę kosztu niż NAS100 (0.1% RT to dużo)
    assert d["XAUUSD"]["score_dvol_per_cost"] > d["NAS100"]["score_dvol_per_cost"] > 0
    # sortowanie: wiarygodne score na górze, nulle na końcu
    syms = table["symbol"].to_list()
    assert syms[0] == "XAUUSD" and set(syms[-3:]) == {"EURUSD", "BTCUSD", "US500"}
