"""Testy loadera FRED: parsowanie, cache offline (bez sieci), snapshoty w repo."""

import pandas as pd
import pytest

from quantlab_research.fred import (
    FRED_SERIES,
    fetch_series,
    parse_fred_csv,
)

SAMPLE = "observation_date,VIXCLS\n1990-01-02,17.24\n1990-01-03,.\n1990-01-04,18.19\n"


def test_parse_pomija_braki():
    s = parse_fred_csv(SAMPLE, "VIXCLS")
    # wiersz z '.' usunięty -> 2 obserwacje
    assert len(s) == 2
    assert s.iloc[0] == 17.24
    assert s.index[0] == pd.Timestamp("1990-01-02", tz="UTC")
    assert s.name == "VIXCLS"


def test_parse_zla_seria():
    with pytest.raises(ValueError, match="zła seria"):
        parse_fred_csv(SAMPLE, "DGS10")


def test_fetch_uzywa_downloadera_i_cache(tmp_path):
    calls = []

    def fake(series_id: str) -> str:
        calls.append(series_id)
        return SAMPLE

    s1 = fetch_series("VIXCLS", cache_dir=tmp_path, downloader=fake)
    assert len(s1) == 2
    assert calls == ["VIXCLS"]
    # drugie wywołanie czyta cache — downloader NIE wołany ponownie
    s2 = fetch_series("VIXCLS", cache_dir=tmp_path, downloader=fake)
    assert calls == ["VIXCLS"]
    assert s2.equals(s1)
    assert (tmp_path / "fred_VIXCLS.csv").exists()


def test_force_refresh_pomija_cache(tmp_path):
    calls = []

    def fake(series_id: str) -> str:
        calls.append(series_id)
        return SAMPLE

    fetch_series("VIXCLS", cache_dir=tmp_path, downloader=fake)
    fetch_series("VIXCLS", cache_dir=tmp_path, downloader=fake, force_refresh=True)
    assert calls == ["VIXCLS", "VIXCLS"]


def test_snapshoty_w_repo_czytelne():
    # Integracja offline: pliki zacommitowane w research/data_cache/.
    for sid in ("VIXCLS", "DTWEXBGS", "DFII10"):
        s = fetch_series(sid)  # domyślny DATA_CACHE_DIR = repo
        assert len(s) > 100
        assert s.index.tz is not None
        assert s.name == sid


def test_wszystkie_serie_maja_opis():
    assert len(FRED_SERIES) >= 6
    assert all(isinstance(v, str) and v for v in FRED_SERIES.values())
