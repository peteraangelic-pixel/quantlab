"""Odczyt i sanity-check ticków nagranych przez recorder (Warstwa 1)."""

from pathlib import Path

import polars as pl

PRICE_SCALE = 100_000


def load_ticks(data_dir: str | Path = "../data/ticks") -> pl.DataFrame:
    """Wczytuje wszystkie pliki parquet z tickami, sortuje po czasie."""
    files = sorted(Path(data_dir).glob("ticks-*.parquet"))
    if not files:
        raise FileNotFoundError(f"brak plików ticks-*.parquet w {data_dir}")
    df = pl.concat([pl.read_parquet(f) for f in files], how="vertical")
    return df.sort("recv_ts_ms")


def sanity_report(df: pl.DataFrame) -> pl.DataFrame:
    """Raport jakości danych per symbol: liczba ticków, mediana spreadu,
    największa luka czasowa. Uruchamiaj po każdej sesji nagrywania."""
    return (
        df.filter(pl.col("bid").is_not_null() & pl.col("ask").is_not_null())
        .with_columns(
            spread=(pl.col("ask") - pl.col("bid")),
            gap_ms=pl.col("recv_ts_ms").diff().over("symbol"),
        )
        .group_by("symbol")
        .agg(
            n_ticks=pl.len(),
            spread_median=pl.col("spread").median(),
            spread_p95=pl.col("spread").quantile(0.95),
            max_gap_s=(pl.col("gap_ms").max() / 1000.0),
            first_ts=pl.col("recv_ts_ms").min(),
            last_ts=pl.col("recv_ts_ms").max(),
        )
        .sort("symbol")
    )
