"""Deterministyczne dane syntetyczne — demo, testy i CI.

NIE są to dane rynkowe. Służą do (a) pokazania dashboardu bez brokera,
(b) testów jednostkowych, (c) CI, gdzie Actions ma otwarty internet i może
podmienić je na prawdziwe dane z CCXT.

Generatory są w pełni deterministyczne pod danym seed — powtórka desku na
tych samych danych musi dać identyczny wynik (testy determinizmu).
"""

from __future__ import annotations

import numpy as np
import polars as pl


def generate_bars(
    n: int = 500,
    start_ms: int = 1_700_000_000_000,
    timeframe_ms: int = 60_000,
    start_price: float = 100.0,
    vol: float = 0.0008,
    drift: float = 0.0,
    seed: int = 7,
    symbol: str = "SYNTH",
    steps_per_bar: int = 20,
    jump_prob: float = 0.005,
) -> pl.DataFrame:
    """Świece OHLCV z baskingu: losowe bliżej reversion + okresowe reżimy.

    `vol` to odchylenie log-retorna na krok; `drift` na krok. Reżimy
    (wyższa zmienność co ~150 bar) dają realistyczny rysunek drawdownów.
    """
    rng = np.random.default_rng(seed)
    rets = np.empty(n * steps_per_bar)
    for b in range(n):
        regime = 1.0 + (1.5 if (b // 150) % 2 == 1 else 0.0)
        for s in range(steps_per_bar):
            r = rng.normal(drift, vol * regime)
            if rng.random() < jump_prob:
                r += rng.normal(0.0, vol * 6.0)
            rets[b * steps_per_bar + s] = r
    logp = np.log(start_price) + np.cumsum(rets)
    price = np.exp(logp)

    rows = []
    for b in range(n):
        seg = price[b * steps_per_bar : (b + 1) * steps_per_bar]
        o, c = float(seg[0]), float(seg[-1])
        rows.append(
            {
                "ts_ms": start_ms + b * timeframe_ms,
                "symbol": symbol,
                "open": o,
                "high": float(seg.max()),
                "low": float(seg.min()),
                "close": c,
                "volume": float(rng.integers(50, 500)),
                "ticks": int(steps_per_bar),
            }
        )
    return pl.DataFrame(rows)


def generate_ticks(
    n: int = 5_000,
    start_ms: int = 1_700_000_000_000,
    start_price: float = 100.0,
    vol: float = 0.0008,
    spread: float = 0.02,
    seed: int = 11,
    symbol: str = "SYNTH",
) -> pl.DataFrame:
    """Ticki bid/ask w formacie recordera (recv_ts_ms, bid, ask, wolumeny).

    Mid = losowy spacer z reversion do średniej; spread stały w czasie,
    ale w danej chwili realny (mid ± spread/2).
    """
    rng = np.random.default_rng(seed)
    mid = np.empty(n)
    p = start_price
    for i in range(n):
        p += rng.normal(0.0, vol * p) + (start_price - p) * 0.0005
        mid[i] = p
    half = spread / 2.0
    recv = start_ms + np.arange(n, dtype=np.int64) * 1000
    return pl.DataFrame(
        {
            "recv_ts_ms": recv,
            "event_ts_ms": recv - 20,
            "seq": np.arange(n, dtype=np.int64),
            "src": ["synthetic"] * n,
            "symbol": [symbol] * n,
            "bid": mid - half,
            "ask": mid + half,
            "bid_vol": rng.integers(1, 10, n).astype(float),
            "ask_vol": rng.integers(1, 10, n).astype(float),
        }
    )
