"""Replay Engine: odtwarzanie nagranych ticków w porządku czasowym.

Fundament pod Virtual Trading Arena — agent dostaje identyczny strumień,
niezależnie od tego, czy źródłem jest plik, czy (docelowo) live feed.

Użycie:
    from quantlab_research.ticks import load_ticks
    from quantlab_research.replay import replay

    df = load_ticks("../data/ticks")
    for tick in replay(df):                # najszybciej jak się da
        agent.on_tick(tick)
    for tick in replay(df, speed=1.0):     # czas rzeczywisty
        ...
    for tick in replay(df, speed=60.0):    # 60x szybciej
        ...
"""

import time
from collections.abc import Iterator

import polars as pl


def replay(
    df: pl.DataFrame,
    speed: float | None = None,
    start_ts_ms: int | None = None,
    end_ts_ms: int | None = None,
) -> Iterator[dict]:
    """Iteruje ticki posortowane po recv_ts_ms.

    speed=None  → bez opóźnień (backtest);
    speed=1.0   → tempo rzeczywiste; speed=N → N-krotnie szybciej.
    Zakres [start_ts_ms, end_ts_ms] pozwala odtworzyć konkretny dzień.
    """
    if start_ts_ms is not None:
        df = df.filter(pl.col("recv_ts_ms") >= start_ts_ms)
    if end_ts_ms is not None:
        df = df.filter(pl.col("recv_ts_ms") < end_ts_ms)
    df = df.sort("recv_ts_ms")

    prev_ts: int | None = None
    wall_start = time.monotonic()
    sim_start: int | None = None

    for row in df.iter_rows(named=True):
        ts = row["recv_ts_ms"]
        if speed is not None:
            if sim_start is None:
                sim_start = ts
            target_wall = wall_start + (ts - sim_start) / 1000.0 / speed
            delay = target_wall - time.monotonic()
            if delay > 0:
                time.sleep(delay)
        prev_ts = ts
        yield row
