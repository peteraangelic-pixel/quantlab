"""Event study FOMC/CPI (Etap 3 — cechy reżimowe / blackout).

Port z gold-ai-trader (src/analysis/event_study.py). Rozdzielczość DZIENNA:
dla każdego zdarzenia liczymy skumulowany log-zwrot od zamknięcia ostatniej
sesji PRZED zdarzeniem (offset -1 = baza 0) do kolejnych sesji, potem
uśredniamy po zdarzeniach. Mierzy, CZY zdarzenie rusza złotem ponad szum
(t-stat kierunku) i JAK mocno (średni ruch bezwzględny).

Daty zdarzeń: research/data/events/{fomc,cpi}_dates.csv (zweryfikowane
2022-2025 wg kalendarzy Fed/BLS). Zastrzeżenie: średnia po zdarzeniach
maskuje asymetrię hawkish/dovish — rozbicie po treści to warstwa text->feature.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd

EVENTS_DIR = Path(__file__).resolve().parent.parent / "data" / "events"


def load_event_dates(csv_path: str | Path) -> list[pd.Timestamp]:
    """Daty zdarzeń z CSV (kolumna 'date', wiersze '#' pomijane), UTC."""
    frame = pd.read_csv(csv_path, comment="#")
    if "date" not in frame.columns:
        raise ValueError(f"brak kolumny 'date' w {csv_path}")
    return [pd.Timestamp(d, tz="UTC") for d in pd.to_datetime(frame["date"])]


def load_fomc_dates() -> list[pd.Timestamp]:
    """Daty decyzji FOMC z repo (research/data/events/fomc_dates.csv)."""
    return load_event_dates(EVENTS_DIR / "fomc_dates.csv")


def load_cpi_dates() -> list[pd.Timestamp]:
    """Daty publikacji CPI z repo (research/data/events/cpi_dates.csv)."""
    return load_event_dates(EVENTS_DIR / "cpi_dates.csv")


def event_study(
    close: pd.Series,
    event_dates: list[pd.Timestamp],
    window_before: int = 1,
    window_after: int = 3,
) -> pd.DataFrame:
    """Średni skumulowany log-zwrot (%) wokół zdarzeń + t-stat.

    Indeks = offset sesji (-window_before..+window_after; baza = zamknięcie
    sesji -1 przed zdarzeniem). Kolumny: mean_cum_return_pct, std_pct,
    n_events, t_stat, mean_abs_move_pct. t_stat testuje H0: średni zwrot == 0
    (ruch kierunkowy); mean_abs_move_pct = sama wielkość ruchu (zmienność)."""
    close = close.sort_index()
    log_close = pd.Series(np.log(close.to_numpy()), index=close.index)
    offsets = range(-window_before, window_after + 1)
    per_event: dict[int, list[float]] = {o: [] for o in offsets}

    for event in event_dates:
        base_pos = close.index.searchsorted(event.normalize()) - 1
        if base_pos < window_before - 1:
            continue  # zdarzenie przed początkiem danych
        for offset in offsets:
            pos = base_pos + (offset + 1)  # offset -1 -> base_pos
            if pos < 0 or pos >= len(close):
                continue
            cum = (log_close.iloc[pos] - log_close.iloc[base_pos]) * 100.0
            per_event[offset].append(cum)

    rows = []
    for offset in offsets:
        values = per_event[offset]
        n = len(values)
        if n == 0:
            continue
        mean = float(np.mean(values))
        std = float(np.std(values, ddof=1)) if n > 1 else float("nan")
        t_stat = mean / (std / math.sqrt(n)) if n > 1 and std > 0 else float("nan")
        rows.append(
            {
                "offset": offset,
                "mean_cum_return_pct": mean,
                "std_pct": std,
                "n_events": n,
                "t_stat": t_stat,
                "mean_abs_move_pct": float(np.mean(np.abs(values))),
            }
        )
    return pd.DataFrame(rows).set_index("offset")


def blackout_mask(
    index: pd.DatetimeIndex,
    event_dates: list[pd.Timestamp],
    days_before: int = 0,
    days_after: int = 1,
) -> pd.Series:
    """Maska bool po `index`: True w oknie [-days_before, +days_after] wokół
    każdego zdarzenia (dni kalendarzowe). Do wykluczania/oznaczania barów
    okołozdarzeniowych jako cecha reżimowa albo blackout handlu."""
    if index.tz is None:
        raise ValueError("index musi być timezone-aware (UTC)")
    mask = pd.Series(False, index=index)
    for event in event_dates:
        day = event.normalize()
        lo = day - pd.Timedelta(days=days_before)
        hi = day + pd.Timedelta(days=days_after)
        norm = index.normalize()
        mask |= (norm >= lo) & (norm <= hi)
    return mask
