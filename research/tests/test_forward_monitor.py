"""Testy oceny forward-testu.

Sedno: werdykt ma zapadac po KRYTERIACH, nie po krzywej equity. Test
`test_zysk_nie_maskuje_odstepstwa` pilnuje najwazniejszego przypadku — bot
moze zarabiac i JEDNOCZESNIE przestac przypominac swoj backtest.
"""

import numpy as np
import pandas as pd
import pytest

from quantlab_research.forward_monitor import (
    Criteria,
    evaluate,
    load_log,
    r_series,
    rolling_win_rate,
)

SL = 292.35


def _log(rows: list[tuple[str, float, float]], exposure: float = 50.0) -> pd.DataFrame:
    """rows = (side, entry, exit)."""
    return pd.DataFrame({
        "close_time_utc": pd.date_range("2026-08-01", periods=len(rows), freq="h", tz="UTC"),
        "side": [r[0] for r in rows],
        "entry": [r[1] for r in rows],
        "exit": [r[2] for r in rows],
        "net_profit": [(r[2] - r[1]) * (1 if r[0] == "Buy" else -1) for r in rows],
        "directional_exposure_pct": exposure,
    })


def test_R_liczone_z_cen_nie_z_zysku():
    """R ma byc niezalezne od wolumenu — inaczej sizing psuje porownanie."""
    df = _log([("Buy", 4000.0, 4000.0 + SL), ("Sell", 4000.0, 4000.0 - SL)])
    r = r_series(df, SL)
    assert r == pytest.approx([1.0, 1.0])


def test_strata_na_short_ma_znak_ujemny():
    df = _log([("Sell", 4000.0, 4000.0 + SL)])
    assert r_series(df, SL) == pytest.approx([-1.0])


def test_trafialnosc_kroczaca_liczy_tylko_ostatnie_okno():
    r = np.array([1.0] * 20 + [-1.0] * 10)
    assert rolling_win_rate(r, 10) == pytest.approx(0.0)
    assert rolling_win_rate(r, 30) == pytest.approx(20 / 30)
    assert np.isnan(rolling_win_rate(r, 40))


def test_za_malo_transakcji_to_brak_werdyktu():
    df = _log([("Buy", 4000.0, 4100.0)] * 5)
    res = evaluate(df, SL, crit=Criteria(min_trades=30))
    assert res["werdykt"] == "ZA WCZESNIE"
    assert res["naruszenia"] and "za malo transakcji" in res["naruszenia"][0]


def test_trafialnosc_pod_progiem_to_odstepstwo():
    # 30 transakcji, 60% trafien — powyzej zera, ponizej progu oplacalnosci
    rows = [("Buy", 4000.0, 4050.0)] * 18 + [("Buy", 4000.0, 3900.0)] * 12
    res = evaluate(_log(rows), SL, crit=Criteria(min_trades=30))
    assert res["werdykt"].startswith("ODSTEPSTWO")
    assert any("trafianlosc" in n or "trafialnosc" in n for n in res["naruszenia"])


def test_ekspozycja_ponad_granica_to_odstepstwo():
    rows = [("Buy", 4000.0, 4050.0)] * 30
    res = evaluate(_log(rows, exposure=180.0), SL, crit=Criteria(min_trades=30))
    assert res["werdykt"].startswith("ODSTEPSTWO")
    assert any("ekspozycja" in n for n in res["naruszenia"])


def test_zysk_nie_maskuje_odstepstwa_od_rozkladu():
    """Bot zarabia (100% trafien), ale kazda transakcja jest DUZO slabsza niz
    w backtescie — backtest przestal byc jego modelem i to musi byc widoczne."""
    rows = [("Buy", 4000.0, 4000.0 + 0.01 * SL)] * 30  # +0.01R kazda
    bt = np.full(200, 0.19)  # rozklad backtestowy: +0.19R/trx
    res = evaluate(_log(rows), SL, bt_r=bt, crit=Criteria(min_trades=30))
    assert res["sumaR"] > 0, "bot faktycznie zarabia"
    assert res["trafialnosc"] == pytest.approx(1.0)
    assert res["odstepstwo_od_backtestu"] is True
    assert res["werdykt"].startswith("ODSTEPSTWO")


def test_zgodny_z_backtestem_gdy_wszystko_w_normie():
    rows = [("Buy", 4000.0, 4000.0 + 0.2 * SL)] * 30
    bt = np.full(200, 0.19)
    res = evaluate(_log(rows, exposure=100.0), SL, bt_r=bt, crit=Criteria(min_trades=30))
    assert res["naruszenia"] == []
    assert res["werdykt"] == "ZGODNY Z BACKTESTEM"


def test_load_log_wymaga_kolumn(tmp_path):
    p = tmp_path / "zly.csv"
    p.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="nie ma kolumn"):
        load_log(str(p))
