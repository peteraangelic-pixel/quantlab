"""Mikrostruktura rynku — cechy z ticków, na których „widzi" HF-edge.

Kluczowe z artykułu @Naiivy9: **OFI (Order Flow Imbalance)**

    OFI = (Q_bid − Q_ask) / (Q_bid + Q_ask)

OFI > 0 → ciężka strona kupujących → presja w górę; OFI < 0 → ciężka
strona sprzedających. To NIE prognoza, to stan księgi TU I TERAZ — strategia
mean-reversion OFI zakłada, że skrajna jednostronność chwilowo przepycha cenę
poza fair value i wraca. Takich strategii nie widać na świecach 1m — trzeba
ticków (dlatego recorder w quantlab nagrywa bid/ask/vol).

Wszystko liczone per-bucket na tickach w formacie recordera (recv_ts_ms,
bid, ask, bid_vol, ask_vol) — te same dane, co do bars.py.
"""

from __future__ import annotations

from typing import Callable

import numpy as np
import polars as pl

from .bars import parse_timeframe
from .signals import Signal, SignalContext


def order_flow_imbalance(bid_vol: float, ask_vol: float) -> float:
    """OFI = (Q_bid − Q_ask) / (Q_bid + Q_ask). Zakres [-1, +1]."""
    total = bid_vol + ask_vol
    if total <= 0:
        return 0.0
    return (bid_vol - ask_vol) / total


def book_imbalance(bid_vol: float, ask_vol: float) -> float:
    """Aliasy: to samo co OFI (nazwa z literatury market-microstructure)."""
    return order_flow_imbalance(bid_vol, ask_vol)


def compute_micro_features(
    ticks: pl.DataFrame,
    timeframe: str = "1m",
    symbol: str | None = None,
) -> pl.DataFrame:
    """Agreguje ticki do per-bar cech mikrostruktury.

    Kolumny wyjściowe:
        ts_ms        — bucket (jak w bars.ticks_to_bars)
        ofi_last     — OFI ostatniego ticka w buckecie (stan księgi na zamknięciu)
        ofi_mean     — średni OFI w buckecie
        spread_bp    — medianowy spread w bp względem mid
        ticks        — liczba ticków (intensywność handlu)
        vol          — suma wolumenów
        mid_close    — mid ostatniego ticka
    """
    tf_ms = parse_timeframe(timeframe)
    if symbol is not None and "symbol" in ticks.columns:
        ticks = ticks.filter(pl.col("symbol") == symbol)
    if len(ticks) == 0:
        raise ValueError("brak ticków")

    work = ticks.with_columns(
        mid=(pl.col("bid") + pl.col("ask")) / 2.0,
        ofi=(pl.col("bid_vol") - pl.col("ask_vol"))
        / (pl.col("bid_vol") + pl.col("ask_vol") + 1e-12),
        spread_bp=10000.0 * (pl.col("ask") - pl.col("bid"))
        / ((pl.col("bid") + pl.col("ask")) / 2.0 + 1e-12),
    ).with_columns(_bucket=(pl.col("recv_ts_ms") // tf_ms) * tf_ms)

    agg = [
        pl.col("ofi").last().alias("ofi_last"),
        pl.col("ofi").mean().alias("ofi_mean"),
        pl.col("spread_bp").median().alias("spread_bp"),
        pl.len().alias("ticks"),
        (pl.col("bid_vol") + pl.col("ask_vol")).sum().alias("vol"),
        pl.col("mid").last().alias("mid_close"),
    ]
    if "symbol" in work.columns:
        agg.append(pl.col("symbol").first().alias("symbol"))
    feats = (
        work.group_by("_bucket", maintain_order=True)
        .agg(agg)
        .rename({"_bucket": "ts_ms"})
        .sort("ts_ms")
    )
    if "symbol" not in feats.columns:
        feats = feats.with_columns(symbol=pl.lit(""))
    return feats


def ofi_mean_reversion(
    features: pl.DataFrame,
    enter: float = 0.5,
    weight: float = 0.5,
) -> Callable[[SignalContext], Signal]:
    """Strategia OFI: skrajny order flow → przeciwna pozycja (mean reversion).

    `features` = wynik compute_micro_features; strategia czyta OFI zamknięcia
    bucketu (ofi_last) przez mapę ts_ms → wartość, więc desk nie musi nic
    wiedzieć o tickach — widzi zwykłą strategię wagi kapitału.
    """
    if not (0 < enter < 1):
        raise ValueError(f"enter musi być w (0,1), jest {enter}")
    fmap = dict(zip(features["ts_ms"].to_list(), features["ofi_last"].to_list()))

    def strat(ctx: SignalContext) -> Signal:
        ofi = fmap.get(ctx.ts_ms)
        if ofi is None:
            return Signal(None, "ofi: brak cechy dla tego bucketa", meta={"ofi": None})
        if ofi >= enter and ctx.position <= 0:
            return Signal(
                weight,
                f"OFI={ofi:+.2f} >= +{enter:.2f} → popyt → long",
                meta={"ofi": ofi},
            )
        if ofi <= -enter and ctx.position >= 0:
            return Signal(
                -weight,
                f"OFI={ofi:+.2f} <= -{enter:.2f} → podaż → short",
                meta={"ofi": ofi},
            )
        return Signal(None, f"OFI={ofi:+.2f} w neutrum", meta={"ofi": ofi})

    return strat


def micro_edge_summary(features: pl.DataFrame) -> dict:
    """Statystyki cech — pierwszy „przegląd rynku" przed jakimkolwiek tradingiem."""
    ofi = features["ofi_last"].to_numpy()
    return {
        "n_bars": len(features),
        "ofi_mean": float(np.nanmean(ofi)),
        "ofi_std": float(np.nanstd(ofi)),
        "ofi_p95": float(np.nanpercentile(np.abs(ofi), 95)),
        "share_extreme": float(np.nanmean(np.abs(ofi) >= 0.5)),
        "spread_bp_median": float(np.nanmedian(features["spread_bp"].to_numpy())),
        "ticks_median": float(np.nanmedian(features["ticks"].to_numpy())),
    }
