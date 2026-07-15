"""Loader szeregów makro FRED z lokalnym cache CSV (Etap 3 — cechy reżimowe).

Port z projektu gold-ai-trader (src/data/fred_fetcher.py), odcięty od jego
`src.config`. Offline-first: jeśli plik cache jest, sieć nie jest dotykana;
w repo leżą już snapshoty w research/data_cache/ (patrz FRED_SERIES).

Dwa tryby pobrania (gdy brak cache): publiczny endpoint fredgraph.csv (bez
klucza) albo oficjalne API z kluczem FRED_API_KEY. Testy wstrzykują
`downloader` i nie ruszają sieci.
"""

from __future__ import annotations

import io
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

import pandas as pd

# Katalog cache w repo (snapshoty zacommitowane — powtarzalność offline).
DATA_CACHE_DIR = Path(__file__).resolve().parent.parent / "data_cache"

# Sygnały makro (dzienne, wszystkie na FRED). Klucz = ID serii FRED.
FRED_SERIES: dict[str, str] = {
    "DFII10": "10Y realna rentowność (TIPS) — koszt alternatywny złota",
    "T10YIE": "10Y breakeven inflacji",
    "DGS10": "10Y nominalna rentowność Treasury",
    "DGS2": "2Y nominalna rentowność Treasury",
    "VIXCLS": "VIX (CBOE) — reżim zmienności",
    "DTWEXBGS": "Broad Dollar Index — proxy DXY",
    "DFF": "efektywna stopa Fed funds",
    "DGS3MO": "3M rentowność Treasury",
}

_FREDGRAPH_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
_API_URL = (
    "https://api.stlouisfed.org/fred/series/observations"
    "?series_id={series_id}&api_key={api_key}&file_type=json"
)


def _download_fredgraph(series_id: str) -> str:
    url = _FREDGRAPH_URL.format(series_id=urllib.parse.quote(series_id))
    with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310
        return resp.read().decode("utf-8")


def _download_api(series_id: str, api_key: str) -> str:
    url = _API_URL.format(
        series_id=urllib.parse.quote(series_id),
        api_key=urllib.parse.quote(api_key),
    )
    with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310
        payload = json.loads(resp.read().decode("utf-8"))
    lines = [f"observation_date,{series_id}"]
    for obs in payload["observations"]:
        lines.append(f"{obs['date']},{obs['value']}")
    return "\n".join(lines) + "\n"


def parse_fred_csv(text: str, series_id: str) -> pd.Series:
    """CSV formatu fredgraph -> pd.Series (DatetimeIndex UTC, float).

    Braki FRED ('.') -> NaN i USUWANE (szereg = tylko faktyczne obserwacje)."""
    frame = pd.read_csv(io.StringIO(text))
    date_col, value_col = frame.columns[0], frame.columns[1]
    if value_col.upper() != series_id.upper():
        raise ValueError(
            f"oczekiwano kolumny {series_id!r}, jest {value_col!r} — zła seria?"
        )
    idx = pd.to_datetime(frame[date_col], utc=True)
    values = pd.to_numeric(frame[value_col], errors="coerce")
    series = pd.Series(values.to_numpy(), index=idx, name=series_id).dropna()
    series.index.name = "date"
    return series


def fetch_series(
    series_id: str,
    cache_dir: str | Path = DATA_CACHE_DIR,
    api_key: str | None = None,
    force_refresh: bool = False,
    downloader: Callable[[str], str] | None = None,
) -> pd.Series:
    """Zwraca szereg FRED; pobiera z sieci tylko przy braku cache (albo force).

    api_key domyślnie z env FRED_API_KEY. `downloader(series_id)->str` pozwala
    testom podać źródło bez sieci."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / f"fred_{series_id}.csv"

    if cache_path.exists() and not force_refresh:
        return parse_fred_csv(cache_path.read_text(encoding="utf-8"), series_id)

    api_key = api_key if api_key is not None else os.environ.get("FRED_API_KEY", "")
    if downloader is not None:
        text = downloader(series_id)
    elif api_key:
        text = _download_api(series_id, api_key)
    else:
        text = _download_fredgraph(series_id)

    series = parse_fred_csv(text, series_id)  # walidacja PRZED zapisem cache
    cache_path.write_text(text, encoding="utf-8")
    return series


def fetch_all(
    cache_dir: str | Path = DATA_CACHE_DIR,
    force_refresh: bool = False,
) -> dict[str, pd.Series]:
    """Wszystkie sygnały FRED_SERIES (z cache, jeśli jest)."""
    return {
        sid: fetch_series(sid, cache_dir=cache_dir, force_refresh=force_refresh)
        for sid in FRED_SERIES
    }
