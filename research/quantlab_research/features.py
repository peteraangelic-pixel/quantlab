"""Cechy mikrostrukturalne z ticków (Etap 2). Wszystko wektorowo w polars.

Zasada NO-LOOKAHEAD (testowana w research/tests/test_features.py):
- cechy bara t używają wyłącznie ticków z wnętrza barów <= t;
- etykieta bara t używa wyłącznie przyszłości (i jest null na końcu serii);
- etykieta jest WYKONYWALNA: long = kupno po ask teraz, sprzedaż po bid
  za `horizon` barów — spread jest wliczony w samą etykietę, nie doliczany
  po fakcie. Prowizję odejmuje się osobno (stała w jednostkach zwrotu).

Bary są RZADKIE: sekundy bez ticków nie tworzą wierszy. Zwroty liczone
bar-do-bara mieszają więc różne odstępy czasu — dla cech to akceptowalne
(tempo ticków samo w sobie jest informacją), dla etykiety horyzont jest
liczony w barach Z DANYMI, co przy nocnych przerwach wydłuża czas
kalendarzowy. Świadomy kompromis v1.
"""

from __future__ import annotations

import polars as pl

#: Okna (w barach) dla cech kroczących.
WINDOWS = (5, 30, 120)


def make_bars(df: pl.DataFrame, every: str = "1s") -> pl.DataFrame:
    """Ticki (schemat recordera) → bary czasowe per symbol."""
    return (
        df.filter(pl.col("bid").is_not_null() & pl.col("ask").is_not_null())
        .with_columns(
            ts=pl.from_epoch("recv_ts_ms", time_unit="ms"),
            mid=(pl.col("bid") + pl.col("ask")) / 2,
            spread=pl.col("ask") - pl.col("bid"),
        )
        .sort("ts")
        .group_by_dynamic("ts", every=every, group_by="symbol")
        .agg(
            bid_last=pl.col("bid").last(),
            ask_last=pl.col("ask").last(),
            mid_last=pl.col("mid").last(),
            mid_high=pl.col("mid").max(),
            mid_low=pl.col("mid").min(),
            spread_mean=pl.col("spread").mean(),
            n_ticks=pl.len(),
        )
        .sort("symbol", "ts")
    )


def add_features(bars: pl.DataFrame, windows: tuple[int, ...] = WINDOWS) -> pl.DataFrame:
    """Cechy krzoczące per symbol — wyłącznie z przeszłości (rolling/shift)."""
    log_mid = pl.col("mid_last").log()
    exprs: list[pl.Expr] = [
        log_mid.diff().over("symbol").alias("ret_1"),
        (pl.col("ask_last") - pl.col("bid_last")).alias("spread_last"),
        # pora dnia (cyklicznie) — sesje mają własne reżimy spreadu/vol
        (2 * 3.141592653589793 * pl.col("ts").dt.hour() / 24).sin().alias("tod_sin"),
        (2 * 3.141592653589793 * pl.col("ts").dt.hour() / 24).cos().alias("tod_cos"),
    ]
    for w in windows:
        exprs += [
            (log_mid - log_mid.shift(w)).over("symbol").alias(f"ret_{w}"),
            log_mid.diff().rolling_std(w).over("symbol").alias(f"vol_{w}"),
            pl.col("n_ticks").rolling_mean(w).over("symbol").alias(f"tickrate_{w}"),
            (
                (pl.col("spread_mean") - pl.col("spread_mean").rolling_mean(w))
                / (pl.col("spread_mean").rolling_std(w) + 1e-12)
            )
            .over("symbol")
            .alias(f"spread_z_{w}"),
            (
                (pl.col("mid_high").rolling_max(w) - pl.col("mid_low").rolling_min(w))
                / pl.col("mid_last")
            )
            .over("symbol")
            .alias(f"range_{w}"),
        ]
    return bars.with_columns(exprs)


def add_label(bars: pl.DataFrame, horizon: int = 30) -> pl.DataFrame:
    """Etykieta wykonywalna: zwrot log z kupna po ask TERAZ i sprzedaży po
    bid za `horizon` barów (long), oraz lustrzany short. Ostatnie `horizon`
    barów ma null — nie znamy przyszłości."""
    fwd_bid = pl.col("bid_last").shift(-horizon).over("symbol")
    fwd_ask = pl.col("ask_last").shift(-horizon).over("symbol")
    return bars.with_columns(
        label_long=(fwd_bid.log() - pl.col("ask_last").log()),
        label_short=(pl.col("bid_last").log() - fwd_ask.log()),
        # symetryczny cel regresji: przyszły zwrot mid (bez spreadu) —
        # spread wraca przy OCENIE przez label_long/short
        fwd_mid_ret=(
            ((fwd_bid + fwd_ask) / 2).log() - pl.col("mid_last").log()
        ),
    )


def feature_columns(df: pl.DataFrame) -> list[str]:
    """Kolumny cech (bez etykiet, kluczy i surowych cen)."""
    skip = {
        "symbol", "ts", "bid_last", "ask_last", "mid_last", "mid_high",
        "mid_low", "label_long", "label_short", "fwd_mid_ret",
    }
    return [c for c in df.columns if c not in skip]


def build_dataset(
    ticks: pl.DataFrame,
    symbol: str,
    every: str = "1s",
    horizon: int = 30,
    windows: tuple[int, ...] = WINDOWS,
) -> pl.DataFrame:
    """Ticki → gotowy zbiór (cechy + etykiety), bez wierszy z nullami
    z rozgrzewki okien i z końcówki horyzontu."""
    from quantlab_research.vol_windows import add_vol_window_feature

    bars = add_vol_window_feature(make_bars(ticks.filter(pl.col("symbol") == symbol), every))
    df = add_label(add_features(bars, windows), horizon)
    return df.drop_nulls()
