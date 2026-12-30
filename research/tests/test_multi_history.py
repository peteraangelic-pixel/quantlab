"""Testy loadera wielosymbolowego: mapowanie nazw, glob po prefiksie,
dostępne symbole, oraz integracja na realnych plikach z research/data/history/."""

import polars as pl
import pytest

from quantlab_research.multi_history import (
    SYMBOL_FILE_PREFIX,
    available_symbols,
    load_all,
    load_symbol,
    summary,
)


def _write_csv(path, rows):
    lines = ["timestamp,open,high,low,close"]
    for ts, o, h, low, c in rows:
        lines.append(f"{ts},{o},{h},{low},{c}")
    path.write_text("\n".join(lines) + "\n")


def test_load_symbol_mapuje_prefiks(tmp_path):
    # XTIUSD -> plik lightcmdusd_h1_bid_*.csv
    _write_csv(
        tmp_path / "lightcmdusd_h1_bid_20150101_20260715.csv",
        [(3_600_000, 50, 51, 49, 50.5), (7_200_000, 50.5, 52, 50, 51.5)],
    )
    df = load_symbol("XTIUSD", data_dir=tmp_path)
    assert df["close"].to_list() == [50.5, 51.5]


def test_glob_bierze_najnowszy_zakres(tmp_path):
    _write_csv(tmp_path / "eurusd_h1_bid_20150101_20200101.csv", [(3_600_000, 1, 1, 1, 1.1)])
    _write_csv(
        tmp_path / "eurusd_h1_bid_20150101_20260715.csv",
        [(3_600_000, 1, 1, 1, 1.2), (7_200_000, 1.2, 1.3, 1.1, 1.25)],
    )
    df = load_symbol("EURUSD", data_dir=tmp_path)
    # wybrany nowszy plik (2 bary, close 1.2/1.25)
    assert len(df) == 2
    assert df["close"].to_list() == [1.2, 1.25]


def test_nieznany_symbol():
    with pytest.raises(KeyError, match="nieznany symbol"):
        load_symbol("GOLD", data_dir=".")


def test_brak_pliku(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_symbol("EURUSD", data_dir=tmp_path)


def test_available_symbols(tmp_path):
    _write_csv(tmp_path / "eurusd_h1_bid_1_2.csv", [(3_600_000, 1, 1, 1, 1.1)])
    _write_csv(tmp_path / "btcusd_h1_bid_1_2.csv", [(3_600_000, 1, 1, 1, 100)])
    assert available_symbols(tmp_path) == ["BTCUSD", "EURUSD"]


def test_summary_liczy_zmiennosc(tmp_path):
    # dwa bary, log-zwrot znany -> summary ma kolumny i annualizuje bez błędu
    _write_csv(
        tmp_path / "usdjpy_h1_bid_1_2.csv",
        [(3_600_000, 100, 101, 99, 100), (7_200_000, 100, 102, 100, 110)],
    )
    s = summary(tmp_path)
    r = s.row(0, named=True)
    assert r["symbol"] == "USDJPY"
    assert r["n_bars"] == 2
    assert r["ann_vol_pct"] >= 0.0


# --- Integracja: realne pliki zacommitowane w research/data/history/ ---


def test_realne_dane_szesc_symboli():
    syms = available_symbols()
    assert set(syms) == set(SYMBOL_FILE_PREFIX)  # wszystkie 6 obecne


def test_realne_dane_laduja_sie():
    data = load_all()
    assert len(data) == 6
    for sym, df in data.items():
        assert len(df) > 50_000, f"{sym}: podejrzanie mało barów ({len(df)})"
        assert df["ts_ms"].is_sorted()
        # ceny dodatnie i skończone
        assert df["close"].min() > 0


def test_realne_zmiennosc_ranking_sensowny():
    s = summary()
    vol = {r["symbol"]: r["ann_vol_pct"] for r in s.iter_rows(named=True)}
    # krypto najbardziej zmienne, FX najmniej — sanity kolejności
    assert vol["BTCUSD"] > vol["US500"] > vol["EURUSD"]
    assert vol["XTIUSD"] > vol["USDJPY"]
