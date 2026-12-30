"""Testy okien zmienności: kalendarz, maski (pandas/polars parzystość),
cecha reżimowa i profil spreadu jako model kosztów."""

from datetime import datetime, timezone

import pandas as pd
import polars as pl

from quantlab_research import vol_windows as vw


def _epoch_ms(*args: int) -> int:
    return int(datetime(*args, tzinfo=timezone.utc).timestamp() * 1000)


def test_kalendarz_per_instrument():
    assert vw.windows_for("xauusd") == (vw.US_MACRO,)
    labels = {w.label for w in vw.windows_for("USDJPY")}
    assert labels == {"us_macro", "tokyo"}
    # nieznany symbol dostaje bezpieczne minimum, nie KeyError
    assert vw.windows_for("COŚNOWEGO") == (vw.US_MACRO,)


def test_mask_okno_makro_i_metronomy():
    # 2026-07-19 to niedziela — kotwica dla okna weekendowego ropy.
    sunday = pd.Timestamp("2026-07-19", tz="UTC")
    assert sunday.dayofweek == 6
    index = pd.date_range(sunday, periods=48, freq="h", tz="UTC")  # nd + pn

    m_gold = vw.mask(index, "XAUUSD")
    assert m_gold[index.hour == 13].all()  # makro USA
    assert not m_gold[index.hour == 7].any()  # Tokio to nie okno złota

    m_jpy = vw.mask(index, "USDJPY")
    assert m_jpy[index.hour == 7].all()

    m_oil = vw.mask(index, "XTIUSD")
    sunday_2200 = (index.hour == 22) & (index.dayofweek == 6)
    monday_2200 = (index.hour == 22) & (index.dayofweek == 0)
    assert m_oil[sunday_2200].all()
    assert not m_oil[monday_2200].any()


def test_expr_zgodne_z_mask():
    index = pd.date_range("2026-07-19", periods=72, freq="h", tz="UTC")
    for symbol in ("XAUUSD", "USDJPY", "XTIUSD", "BTCUSD", "NAS100"):
        expected = vw.mask(index, symbol).to_numpy()
        got = (
            pl.DataFrame({"ts": index.tz_localize(None)})
            .with_columns(pl.col("ts").dt.replace_time_zone("UTC"))
            .select(vw.expr(symbol))
            .to_series()
            .to_numpy()
        )
        assert (expected == got).all(), symbol


def test_cecha_rezimowa_wiele_symboli():
    ts = [
        datetime(2026, 7, 15, 13, 0, tzinfo=timezone.utc),  # makro USA
        datetime(2026, 7, 15, 7, 0, tzinfo=timezone.utc),  # Tokio
        datetime(2026, 7, 15, 3, 0, tzinfo=timezone.utc),  # nic
    ]
    bars = pl.DataFrame(
        {"symbol": ["XAUUSD", "XAUUSD", "USDJPY"], "ts": [ts[0], ts[1], ts[1]]}
    )
    out = vw.add_vol_window_feature(bars)
    assert out["in_vol_window"].to_list() == [1, 0, 1]
    assert out["in_vol_window"].dtype == pl.Int8


def test_profil_spreadu_wykrywa_eksplozje_w_oknie():
    # Syntetyk: XAUUSD ma spread 0.30 o 13 UTC (okno) i 0.10 o 03 UTC
    # (poza), do tego 3× gęstsze tiki w oknie.
    rows = []
    for i in range(300):
        rows.append({"symbol": "XAUUSD", "recv_ts_ms": _epoch_ms(2026, 7, 15, 13) + i * 1000,
                     "bid": 2400.00, "ask": 2400.30})
    for i in range(100):
        rows.append({"symbol": "XAUUSD", "recv_ts_ms": _epoch_ms(2026, 7, 15, 3) + i * 1000,
                     "bid": 2400.00, "ask": 2400.10})
    ticks = pl.DataFrame(rows)

    profile = vw.spread_profile(ticks)
    assert set(profile["hour"].to_list()) == {3, 13}

    cmp = vw.window_vs_rest(profile)
    row = cmp.to_dicts()[0]
    assert row["symbol"] == "XAUUSD"
    assert abs(row["spread_ratio"] - 3.0) < 1e-9
    assert row["tickrate_ratio"] > 2.9
    assert row["n_ticks_in"] == 300 and row["n_ticks_out"] == 100


def test_build_dataset_zawiera_ceche_okna():
    from quantlab_research.features import build_dataset, feature_columns

    rows = []
    for i in range(600):
        rows.append(
            {
                "symbol": "XAUUSD",
                "recv_ts_ms": _epoch_ms(2026, 7, 15, 12) + i * 1000,
                "bid": 2400.0 + 0.01 * (i % 7),
                "ask": 2400.2 + 0.01 * (i % 7),
            }
        )
    df = build_dataset(pl.DataFrame(rows), "XAUUSD", every="1s", horizon=5, windows=(5,))
    assert "in_vol_window" in feature_columns(df)
    assert df["in_vol_window"].to_list() == [1] * len(df)  # 12 UTC = okno makro
