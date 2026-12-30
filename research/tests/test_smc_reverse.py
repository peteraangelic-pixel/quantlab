"""Testy odtwarzania reguly wejscia Smart_Trade (smc_reverse).

Najwazniejszy jest `test_cechy_nie_zalezą_od_przyszlosci`: look-ahead wracal
w tym projekcie dwukrotnie (bar 4H w trakcie formowania, dzien z zamkniecia
biezacego dnia), za kazdym razem produkujac wyniki, ktore trzeba bylo wycofac.
"""

import numpy as np
import pandas as pd
import pytest

from quantlab_research.smc_reverse import (
    FEATURES,
    Bars,
    ConfigRun,
    build_dataset,
    features_at,
    open_count_at,
    running_extreme,
)


def _write_bars(tmp_path, n_days: int = 12, seed: int = 0):
    """Syntetyczne bary M5/H1/H4/D1 o spojnej hierarchii (H1 z M5 itd.)."""
    rng = np.random.default_rng(seed)
    n = n_days * 24 * 12  # bary M5
    idx = pd.date_range("2026-01-01", periods=n, freq="5min", tz="UTC").tz_localize(None)
    step = rng.normal(0, 1.0, n).cumsum() + 2000.0
    m5 = pd.DataFrame(
        {
            "open": step,
            "high": step + np.abs(rng.normal(0, 0.6, n)),
            "low": step - np.abs(rng.normal(0, 0.6, n)),
            "close": step + rng.normal(0, 0.2, n),
            "n": 100,
        },
        index=idx,
    )
    m5.to_parquet(tmp_path / "XAUUSD_m5.parquet")
    for tf, rule in (("h1", "1h"), ("h4", "4h"), ("d1", "1D")):
        b = m5.resample(rule).agg(
            open=("open", "first"), high=("high", "max"),
            low=("low", "min"), close=("close", "last"), n=("n", "sum"),
        ).dropna()
        b.to_parquet(tmp_path / f"XAUUSD_{tf}.parquet")
    return m5


def test_last_closed_bierze_bar_zamkniety_dokladnie_o_t(tmp_path):
    _write_bars(tmp_path)
    bars = Bars(str(tmp_path))
    close_t = bars.tf["h1"]["close_t"]
    j = 50
    # dokladnie w chwili zamkniecia bar JEST juz znany
    assert bars.last_closed("h1", close_t[j]) == j
    # milisekunde wczesniej — jeszcze nie
    assert bars.last_closed("h1", close_t[j] - np.timedelta64(1, "ms")) == j - 1


def test_running_extreme_nie_zaglada_za_t(tmp_path):
    m5 = _write_bars(tmp_path)
    bars = Bars(str(tmp_path))
    t = bars.tf["m5"]["close_t"][500]
    lo, hi, _ = running_extreme(bars, "h4", t)
    j4 = bars.forming("h4", t)
    start = bars.tf["h4"]["open_t"][j4]
    seg = m5[(m5.index >= pd.Timestamp(start)) & (m5.index < pd.Timestamp(t))]
    assert lo == pytest.approx(seg["low"].min())
    assert hi == pytest.approx(seg["high"].max())
    # zakres bara 4H liczony do konca (z przyszloscia) bylby INNY
    j_closed_range = bars.tf["h4"]["l"][j4]
    assert lo >= j_closed_range - 1e-9


def test_cechy_nie_zaleza_od_przyszlosci(tmp_path):
    """Podmiana WSZYSTKICH barow po chwili t nie moze ruszyc cech w t."""
    _write_bars(tmp_path)
    bars = Bars(str(tmp_path))
    t = bars.tf["m5"]["close_t"][900]
    px = float(bars.tf["m5"]["c"][900])
    before = features_at(bars, t, px)
    assert before is not None

    # dopisujemy absurdalna przyszlosc: skok o 500 w gore we wszystkich ramach
    for tf in ("m5", "h1", "h4", "d1"):
        d = bars.tf[tf]
        future = d["open_t"] > t
        for k in ("o", "h", "l", "c"):
            d[k] = np.where(future, d[k] + 500.0, d[k])
    after = features_at(bars, t, px)

    assert after is not None
    np.testing.assert_allclose(before, after, rtol=0, atol=0)
    assert len(before) == len(FEATURES)


def test_cenzura_slotow_wyklucza_zajete_momenty():
    spans = [(1_000, 2_000), (1_500, 3_000)]
    assert open_count_at(spans, 900) == 0
    assert open_count_at(spans, 1_200) == 1
    assert open_count_at(spans, 1_800) == 2
    assert open_count_at(spans, 3_100) == 0
    # koniec przedzialu jest otwarty: w chwili zamkniecia slot jest juz wolny
    assert open_count_at(spans, 2_000) == 1


def test_negatywy_z_zajetymi_slotami_nie_trafiaja_do_zbioru(tmp_path):
    """Bot z kompletem otwartych pozycji nie MOGL wejsc — takie bary nie sa
    jego decyzja 'nie' i nie wolno ich uczyc jako negatywy."""
    _write_bars(tmp_path)
    bars = Bars(str(tmp_path))
    m5_close = bars.tf["m5"]["close_t"]

    def ms(i):
        return int(pd.Timestamp(m5_close[i]).value // 1_000_000)

    # dwa wejscia: miedzy nimi pozycja jest trzymana (slot zajety)
    cfg = ConfigRun(
        name="fake",
        params={"MaxOpenPositions": 1},
        entries=[
            {"t_ms": ms(900), "side": 1, "px": 2000.0},
            {"t_ms": ms(1800), "side": -1, "px": 2000.0},
        ],
        spans=[(ms(900), ms(1500)), (ms(1800), ms(1900))],
    )
    df = build_dataset(bars, [cfg], years={2026}, neg_every=3, seed=0)
    assert (df["label"] != 0).sum() == 2, "oba wejscia musza byc w zbiorze"
    neg_t = df.loc[df["label"] == 0, "t"].to_numpy()
    zajete = [t for t in neg_t if ms(900) <= int(pd.Timestamp(t).value // 1_000_000) < ms(1500)]
    assert not zajete, f"{len(zajete)} negatywow z zajetym slotem przeciekło do zbioru"
