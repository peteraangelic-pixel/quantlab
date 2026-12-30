"""Testy loadera historii Dukascopy: oba formaty CSV, filtr barów flat,
stempel pseudo-ticka na KOŃCU bara (no-lookahead)."""

import polars as pl

from quantlab_research.history import HOUR_MS, load_dukascopy_h1, to_pseudo_ticks


def test_epoch_ms_format(tmp_path):
    p = tmp_path / "epoch.csv"
    p.write_text(
        "timestamp,open,high,low,close,volume\n"
        "3600000,100,101,99,100.5,1.0\n"
        "7200000,100.5,102,100,101.5,2.0\n"
    )
    df = load_dukascopy_h1(p)
    assert df["ts_ms"].to_list() == [3_600_000, 7_200_000]
    assert df["close"].to_list() == [100.5, 101.5]


def test_gmt_time_format(tmp_path):
    p = tmp_path / "gmt.csv"
    p.write_text(
        "Gmt time,Open,High,Low,Close\n"
        "02.01.2022 01:00:00.000,1800,1801,1799,1800.5\n"
    )
    df = load_dukascopy_h1(p)
    # 2022-01-02 01:00 UTC
    assert df["ts_ms"][0] == 1_641_085_200_000
    assert df["close"][0] == 1800.5


def test_flat_bars_filtered(tmp_path):
    p = tmp_path / "flat.csv"
    p.write_text(
        "timestamp,open,high,low,close,volume\n"
        "0,100,100,100,100,0\n"  # flat (weekend) — do odrzucenia
        "3600000,100,101,99,100.5,1\n"
    )
    assert len(load_dukascopy_h1(p, drop_flat=True)) == 1
    assert len(load_dukascopy_h1(p, drop_flat=False)) == 2


def test_pseudo_ticks_stamped_at_bar_end():
    bars = pl.DataFrame(
        {"ts_ms": [0], "open": [100.0], "high": [101.0], "low": [99.0], "close": [100.5]}
    )
    ticks = to_pseudo_ticks(bars, spread=0.3)
    # close bara [0, 1h) jest znany dopiero o 1h — stempel na końcu bara.
    assert ticks["recv_ts_ms"][0] == HOUR_MS
    assert ticks["bid"][0] == 100.5
    assert ticks["ask"][0] == 100.8
