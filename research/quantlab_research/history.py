"""Historia XAUUSD z Dukascopy (H1, strona BID) — most do danych z projektu
gold-ai-trader (C:/msys64/home/Vizua/cTrader, data/dukascopy/).

Źródło i jego ograniczenia (za README tamtego projektu, 2026-07-11):
- `xauusd_h1_bid.csv` (epoch-ms): 2004-01-01 → 2026-05-15, rola: DŁUGA
  HISTORIA TRENINGU (2004–2021). Segment 2023+ jest DZIURAWY (luki do ~65
  dni) — do OOS 2022+ NIE używać. Płaskie bary odfiltrowane u źródła.
- `xauusd-h1-bid-2022-01-01-2026-07-10_loader.csv` ('Gmt time'):
  2022-01-01 → 2026-07-09, PEŁNE pokrycie, rola: OOS TEST 2022+.
  32,6% barów flat (o==h==l==c), ~90% z nich to weekendy — filtrujemy.
- Cena BID (~pół spreadu poniżej mid) — właściwość, nie błąd.
- Zgodność z feedem cTrader zweryfikowana: corr zwrotów H1 = 0,9992.

Pseudo-ticki: 1 bar H1 → 1 tick na ZAMKNIĘCIU bara (recv_ts = koniec bara
— close nie istnieje wcześniej, inaczej byłby lookahead), bid = close,
ask = close + spread (parametr; historia spreadu nie istnieje w tym
źródle — do badań kosztowych służą WYŁĄCZNIE własne nagrania recordera).
"""

from __future__ import annotations

from pathlib import Path

import polars as pl

HOUR_MS = 3_600_000


def load_dukascopy_h1(path: str | Path, drop_flat: bool = True) -> pl.DataFrame:
    """Wczytuje H1 CSV Dukascopy w obu formatach (auto-detekcja po nagłówku):
    epoch-ms (`timestamp,open,...`) lub 'Gmt time' (dd.mm.yyyy HH:MM:SS.fff).
    Zwraca: ts_ms (początek bara, UTC), open/high/low/close (bid)."""
    head = Path(path).open(encoding="utf-8").readline()
    if head.lower().startswith("timestamp"):
        df = pl.read_csv(path).select(
            ts_ms=pl.col("timestamp"),
            open=pl.col("open"),
            high=pl.col("high"),
            low=pl.col("low"),
            close=pl.col("close"),
        )
    else:  # format 'Gmt time'
        raw = pl.read_csv(path)
        time_col = raw.columns[0]
        df = raw.select(
            ts_ms=pl.col(time_col)
            .str.to_datetime("%d.%m.%Y %H:%M:%S%.3f", time_zone="UTC")
            .dt.epoch(time_unit="ms"),
            open=pl.col("Open"),
            high=pl.col("High"),
            low=pl.col("Low"),
            close=pl.col("Close"),
        )
    if drop_flat:
        df = df.filter(
            ~(
                (pl.col("open") == pl.col("high"))
                & (pl.col("high") == pl.col("low"))
                & (pl.col("low") == pl.col("close"))
            )
        )
    return df.sort("ts_ms")


def to_pseudo_ticks(
    bars: pl.DataFrame,
    symbol: str = "XAUUSD",
    spread: float = 0.30,
) -> pl.DataFrame:
    """Bary H1 → pseudo-ticki w schemacie recordera (1 tick = close bara,
    stemplowany KOŃCEM bara). Stały spread to zgrubne założenie — wyniki
    kosztowe z pseudo-ticków traktować jako przybliżenie."""
    return bars.select(
        recv_ts_ms=pl.col("ts_ms") + HOUR_MS,
        symbol=pl.lit(symbol),
        bid=pl.col("close"),
        ask=pl.col("close") + spread,
    )


def load_gold_history(
    data_dir: str | Path = "C:/msys64/home/Vizua/cTrader/data/dukascopy",
) -> dict[str, pl.DataFrame]:
    """Kanoniczny podział z projektu źródłowego:
    train = 2004–2021 (plik epoch-ms, obcięty na 2021-12-31),
    oos   = 2022+     (plik 'Gmt time', pełne pokrycie)."""
    data_dir = Path(data_dir)
    cutoff_ms = 1_640_995_200_000  # 2022-01-01 00:00 UTC
    train = load_dukascopy_h1(data_dir / "xauusd_h1_bid.csv").filter(
        pl.col("ts_ms") < cutoff_ms
    )
    oos = load_dukascopy_h1(
        data_dir / "xauusd-h1-bid-2022-01-01-2026-07-10_loader.csv"
    )
    return {"train": train, "oos": oos}
