"""Testy event study: loader dat, wykrycie ruchu wokół zdarzenia, maska blackout,
czytelność zacommitowanych dat FOMC/CPI."""

import numpy as np
import pandas as pd
import pytest

from quantlab_research.events import (
    blackout_mask,
    event_study,
    load_cpi_dates,
    load_event_dates,
    load_fomc_dates,
)


def test_load_event_dates_pomija_komentarze(tmp_path):
    p = tmp_path / "ev.csv"
    p.write_text("# komentarz\ndate,time_et\n2022-03-16,14:00\n2022-05-04,14:00\n")
    dates = load_event_dates(p)
    assert len(dates) == 2
    assert dates[0] == pd.Timestamp("2022-03-16", tz="UTC")


def test_load_event_dates_wymaga_kolumny(tmp_path):
    p = tmp_path / "bad.csv"
    p.write_text("day\n2022-03-16\n")
    with pytest.raises(ValueError, match="brak kolumny"):
        load_event_dates(p)


def test_event_study_wykrywa_ruch():
    # 40 sesji, płaskie 100 do dnia zdarzenia, potem skok do 105.
    idx = pd.date_range("2022-01-03", periods=40, freq="B", tz="UTC")
    prices = np.full(40, 100.0)
    event = idx[20]
    prices[21:] = 105.0  # ruch po sesji zdarzenia
    close = pd.Series(prices, index=idx)
    res = event_study(close, [event], window_before=1, window_after=3)
    # baza = sesja -1; offset +1 (dzień po zdarzeniu) powinien pokazać ~+4.9%
    assert res.loc[1, "mean_cum_return_pct"] > 4.0
    assert res.loc[-1, "mean_cum_return_pct"] == 0.0  # baza


def test_blackout_mask_oznacza_okno():
    idx = pd.date_range("2022-03-14", periods=6, freq="D", tz="UTC")
    event = pd.Timestamp("2022-03-16", tz="UTC")
    mask = blackout_mask(idx, [event], days_before=1, days_after=1)
    # 03-15, 03-16, 03-17 = True; reszta False
    assert mask.loc["2022-03-15"]
    assert mask.loc["2022-03-16"]
    assert mask.loc["2022-03-17"]
    assert not mask.loc["2022-03-14"]
    assert not mask.loc["2022-03-18"]


def test_blackout_wymaga_tz():
    idx = pd.date_range("2022-03-14", periods=3, freq="D")  # naiwny
    with pytest.raises(ValueError, match="timezone-aware"):
        blackout_mask(idx, [pd.Timestamp("2022-03-16", tz="UTC")])


def test_daty_fomc_cpi_z_repo():
    fomc = load_fomc_dates()
    cpi = load_cpi_dates()
    assert len(fomc) >= 30  # 2022-2025 to ~32 posiedzenia
    assert len(cpi) >= 40
    assert all(d.tz is not None for d in fomc + cpi)
