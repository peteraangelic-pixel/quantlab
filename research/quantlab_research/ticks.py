"""Odczyt ticków nagranych przez recorder (Warstwa 1) — JEDNA implementacja.

Raporty jakości (pokrycie, spread, zegar, detektory problemów) mieszkają w
`quantlab_research.sanity`; tu jest wyłącznie wczytywanie, żeby nie istniały
dwie rozjeżdżające się wersje `load_ticks` (były do 2026-07-25).
"""

from pathlib import Path

import polars as pl

PRICE_SCALE = 100_000


def load_ticks(
    data_dir: str | Path = "../data/ticks", include_partial: bool = False
) -> pl.DataFrame:
    """Wczytuje pliki parquet z tickami i sortuje po recv_ts_ms.

    Recorder pisze części `ticks-YYYYMMDD-HH-<sesja>-<część>.parquet`; plik
    otwarty ma sufiks `.partial` (bez footera) i domyślnie go pomijamy —
    `include_partial=True` próbuje go dołożyć, ale bez footera zwykle jest
    nieczytelny, więc błąd odczytu tolerujemy.
    """
    data_dir = Path(data_dir)
    files = sorted(data_dir.glob("ticks-*.parquet"))
    frames = [pl.read_parquet(f) for f in files]
    if include_partial:
        for p in sorted(data_dir.glob("ticks-*.parquet.partial")):
            try:
                frames.append(pl.read_parquet(p))
            except Exception:  # noqa: BLE001 — plik bez footera bywa nieczytelny
                pass
    if not frames:
        raise FileNotFoundError(f"brak plików ticks-*.parquet w {data_dir}")
    return pl.concat(frames, how="vertical").sort("recv_ts_ms")
