"""Agregacja ticków do świec OHLCV — fundament desku i backtestów.

Desk pracuje na zamkniętych świecach (barach), nie na pojedynczych tickach:
sygnał liczony jest raz na bar, dzięki czemu nie ma przecieku ani
"podglądania" przyszłości. Świece budujemy z mid = (bid + ask) / 2, a wolumen
z bid_vol + ask_vol (FIX daje wolumeny top-of-book).
"""

from __future__ import annotations

from dataclasses import dataclass

import polars as pl

TIMEFRAME_MS: dict[str, int] = {
    "1s": 1_000,
    "5s": 5_000,
    "15s": 15_000,
    "30s": 30_000,
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


def parse_timeframe(timeframe: str) -> int:
    """'5m' -> 300_000 ms. Raised ValueError on nieznany format."""
    try:
        return TIMEFRAME_MS[timeframe]
    except KeyError as exc:
        raise ValueError(
            f"nieznany timeframe {timeframe!r}; dostępne: {sorted(TIMEFRAME_MS)}"
        ) from exc


@dataclass(frozen=True)
class Bar:
    """Jedna zamknięta świeca."""

    ts_ms: int
    symbol: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    ticks: int = 0

    def to_dict(self) -> dict:
        return {
            "ts_ms": self.ts_ms,
            "symbol": self.symbol,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "ticks": self.ticks,
        }


def ticks_to_bars(
    df: pl.DataFrame, timeframe: str = "1m", symbol: str | None = None
) -> pl.DataFrame:
    """Agreguje ticki (bid/ask) do świec OHLCV.

    Bucketing na liczbach całkowitych (recv_ts_ms // tf) * tf — stabilne i
    szybkie, bez konwersji do Datetime. Brak ticków w oknie = brak świecy
    (dziura w danych zostaje widoczna, nie wypełniamy jej sztucznie).
    """
    tf_ms = parse_timeframe(timeframe)
    if symbol is not None and "symbol" in df.columns:
        df = df.filter(pl.col("symbol") == symbol)
    if len(df) == 0:
        return pl.DataFrame(
            schema={
                "ts_ms": pl.Int64,
                "symbol": pl.String,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Float64,
                "ticks": pl.UInt32,
            }
        )

    work = df.with_columns(mid=(pl.col("bid") + pl.col("ask")) / 2.0)
    if "bid_vol" in work.columns and "ask_vol" in work.columns:
        work = work.with_columns(_vol=pl.col("bid_vol") + pl.col("ask_vol"))
    else:
        work = work.with_columns(_vol=pl.lit(0.0))
    if "symbol" not in work.columns:
        work = work.with_columns(symbol=pl.lit(symbol or ""))

    work = work.with_columns(
        _bucket=(pl.col("recv_ts_ms") // tf_ms) * tf_ms
    ).sort("recv_ts_ms")

    return (
        work.group_by("_bucket", maintain_order=True)
        .agg(
            open=pl.col("mid").first(),
            high=pl.col("mid").max(),
            low=pl.col("mid").min(),
            close=pl.col("mid").last(),
            volume=pl.col("_vol").sum(),
            ticks=pl.len().cast(pl.UInt32),
            symbol=pl.col("symbol").first(),
        )
        .rename({"_bucket": "ts_ms"})
        .sort("ts_ms")
    )


def bars_to_frame(bars: list[dict]) -> pl.DataFrame:
    """Lista dictów (Bar.to_dict()) -> spójna ramka polars."""
    if not bars:
        return pl.DataFrame(
            schema={
                "ts_ms": pl.Int64,
                "symbol": pl.String,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Float64,
                "ticks": pl.UInt32,
            }
        )
    return pl.DataFrame(bars)
