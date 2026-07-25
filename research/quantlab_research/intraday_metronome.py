"""Etap 2 intraday: metronom zmienności jako TIMING wejść (prereg 2026-07-19).

Jedyna potwierdzona regularność projektu mówi: CZAS zmienności jest
przewidywalny, kierunek nie. Ten moduł testuje, czy w samych oknach
zmienności (vol_windows.WINDOWS) istnieje krótkoterminowa KONTYNUACJA:
kierunek pierwszych 15 minut okna trzymany do końca okna.

T2 (metronom kierunkowy):
* follow — po K barach od startu okna pozycja = sign(ret od otwarcia okna),
  wyjście na końcu okna; 1 round-turn na instancję okna;
* fade — przeciwny znak (kontrola mechaniki);
* wal/was — always-long/short ograniczone do okna (kontrola bety okna);
* shift(seed) — KONTROLA KALENDARZOWA: identyczna mechanika na kalendarzu
  przesuniętym o losową liczbę godzin (bez nakładki z prawdziwymi oknami);
  16 seedów, raportowana mediana. Jeśli „przewaga" nie znika po
  przesunięciu kalendarza, nie pochodzi z metronomu.

Koszt: konwencja b3/amnesia — pół RT za jednostkę zmiany pozycji; jedna
instancja okna = wejście + wyjście = pełny round-turn.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

from quantlab_research.amnesia import CANON_SEEDS, DEFAULT_COSTS, MINUTE_MS
from quantlab_research.vol_windows import VolWindow, windows_for

ENTRY_MINUTES = 15  # decyzja kierunku po pierwszych 15 minutach okna


def load_bars(data_dir: str | Path, symbol: str, pattern: str = "bars-*.parquet") -> pd.DataFrame:
    """Bary z parquetów backfillu dowolnego okresu (dedup po ts)."""
    import polars as pl

    files = sorted(Path(data_dir).glob(pattern))
    if not files:
        raise FileNotFoundError(f"brak plików {pattern} w {data_dir}")
    df = (
        pl.concat([pl.read_parquet(f) for f in files], how="vertical")
        .filter(pl.col("symbol") == symbol)
        .unique(subset="ts_ms", keep="first")
        .sort("ts_ms")
    )
    return df.select("ts_ms", "open", "high", "low", "close", "tick_volume").to_pandas()


@dataclass(frozen=True)
class Trade:
    ts_entry_ms: int
    gross: float
    net: float
    direction: int


def _window_instances(
    ts_ms: np.ndarray, bar_min: int, windows: tuple[VolWindow, ...]
) -> list[tuple[int, int]]:
    """Instancje okien jako (start_idx, stop_idx wyłącznie) po barach.

    Bar należy do okna, gdy jego godzina UTC (open-time) ∈ hours i dzień
    ISO ∈ weekdays. Instancja = ciągły przebieg barów w oknie (ciągłość
    czasu ≤ 3 bary — luki feedu przerywają instancję)."""
    dt = pd.to_datetime(ts_ms, unit="ms", utc=True)
    hours = dt.hour.to_numpy()
    isodow = (dt.dayofweek + 1).to_numpy()
    in_w = np.zeros(len(ts_ms), dtype=bool)
    for w in windows:
        m = np.isin(hours, list(w.hours))
        if w.weekdays is not None:
            m &= np.isin(isodow, list(w.weekdays))
        in_w |= m
    out: list[tuple[int, int]] = []
    i = 0
    n = len(ts_ms)
    while i < n:
        if not in_w[i]:
            i += 1
            continue
        j = i + 1
        while j < n and in_w[j] and (ts_ms[j] - ts_ms[j - 1]) <= 3 * bar_min * MINUTE_MS:
            j += 1
        out.append((i, j))
        i = j
    return out


def _shift_windows(windows: tuple[VolWindow, ...], shift: int) -> tuple[VolWindow, ...]:
    return tuple(
        VolWindow(w.label + f"+{shift}h", frozenset((h + shift) % 24 for h in w.hours), w.weekdays)
        for w in windows
    )


def _real_hours(windows: tuple[VolWindow, ...]) -> frozenset[int]:
    hs: set[int] = set()
    for w in windows:
        hs |= set(w.hours)
    return frozenset(hs)


def shift_for_seed(windows: tuple[VolWindow, ...], seed: int) -> int:
    """Losowe przesunięcie kalendarza bez nakładki godzin z prawdziwymi
    oknami (deterministyczne per seed)."""
    rng = np.random.default_rng(seed)
    real = _real_hours(windows)
    for _ in range(100):
        shift = int(rng.integers(2, 23))
        shifted = {(h + shift) % 24 for h in real}
        if not (shifted & real):
            return shift
    raise ValueError("nie znaleziono przesunięcia bez nakładki")


def run_windows_arm(
    df: pd.DataFrame,
    windows: tuple[VolWindow, ...],
    bar_min: int,
    cost_rt: float,
    mode: str,  # "follow" | "fade" | "wal" | "was"
) -> list[Trade]:
    ts = df["ts_ms"].to_numpy()
    close = df["close"].to_numpy()
    open_ = df["open"].to_numpy()
    k = max(1, ENTRY_MINUTES // bar_min)
    trades: list[Trade] = []
    for i0, i1 in _window_instances(ts, bar_min, windows):
        entry = i0 + k - 1  # decyzja na close k-tego bara okna
        if entry >= i1 - 1:
            continue  # okno za krótkie, nie ma czego trzymać
        early = close[entry] - open_[i0]
        if mode == "follow":
            d = 0 if early == 0 else (1 if early > 0 else -1)
        elif mode == "fade":
            d = 0 if early == 0 else (-1 if early > 0 else 1)
        elif mode == "wal":
            d = 1
        elif mode == "was":
            d = -1
        else:
            raise ValueError(mode)
        if d == 0:
            continue
        gross = d * (close[i1 - 1] - close[entry])
        trades.append(Trade(int(ts[entry]), float(gross), float(gross - cost_rt), d))
    return trades


def _agg(trades: list[Trade]) -> dict:
    if not trades:
        return {"n": 0, "gross": 0.0, "net": 0.0, "hit": None}
    return {
        "n": len(trades),
        "gross": round(sum(t.gross for t in trades), 2),
        "net": round(sum(t.net for t in trades), 2),
        "hit": round(sum(t.gross > 0 for t in trades) / len(trades), 3),
    }


def run_t2(
    df: pd.DataFrame,
    symbol: str,
    bar_min: int,
    cost_rt: float | None = None,
    seeds: Iterable[int] = CANON_SEEDS,
) -> dict:
    cost_rt = DEFAULT_COSTS[symbol] if cost_rt is None else cost_rt
    windows = windows_for(symbol)
    mid_ms = int(np.median(df["ts_ms"].to_numpy()))

    def halved(trades: list[Trade]) -> tuple[dict, dict]:
        h1 = [t for t in trades if t.ts_entry_ms < mid_ms]
        h2 = [t for t in trades if t.ts_entry_ms >= mid_ms]
        return _agg(h1), _agg(h2)

    out: dict = {"symbol": symbol, "bar_min": bar_min, "cost_rt": cost_rt, "arms": {}}
    for mode in ("follow", "fade", "wal", "was"):
        h1, h2 = halved(run_windows_arm(df, windows, bar_min, cost_rt, mode))
        out["arms"][mode] = {"half1": h1, "half2": h2}
    # kontrola kalendarzowa: follow/fade na przesuniętych oknach (mediana
    # po seedach) + koszt 2x — dla obu kierunków mechaniki
    for mode in ("follow", "fade"):
        sh_nets1, sh_nets2 = [], []
        for seed in seeds:
            shifted = _shift_windows(windows, shift_for_seed(windows, seed))
            h1, h2 = halved(run_windows_arm(df, shifted, bar_min, cost_rt, mode))
            sh_nets1.append(h1["net"])
            sh_nets2.append(h2["net"])
        out["arms"][f"shift_{mode}"] = {
            "half1": {"median_net": round(float(np.median(sh_nets1)), 2), "n_seeds": len(sh_nets1)},
            "half2": {"median_net": round(float(np.median(sh_nets2)), 2), "n_seeds": len(sh_nets2)},
        }
        h1x, h2x = halved(run_windows_arm(df, windows, bar_min, 2 * cost_rt, mode))
        out["arms"][f"{mode}_c2"] = {"half1": h1x, "half2": h2x}
    return out


GATE_BEFORE_MS = 30 * MINUTE_MS
GATE_AFTER_MS = 60 * MINUTE_MS


def entry_gate_mask(ts_ms: np.ndarray, symbol: str, bar_min: int) -> np.ndarray:
    """T3: bramka wejść fakeout — True w [start okna − 30 min,
    koniec okna + 60 min] któregokolwiek okna metronomu symbolu."""
    windows = windows_for(symbol)
    gate = np.zeros(len(ts_ms), dtype=bool)
    for i0, i1 in _window_instances(ts_ms, bar_min, windows):
        lo = ts_ms[i0] - GATE_BEFORE_MS
        hi = ts_ms[i1 - 1] + GATE_AFTER_MS
        gate |= (ts_ms >= lo) & (ts_ms <= hi)
    return gate


def run_t3(df: pd.DataFrame, symbol: str, bar_min: int, cost_rt: float | None = None) -> dict:
    """Fakeout z amnesia.py bramkowany oknami metronomu vs niebramkowany.

    UWAGA skala parametrów: Params amnesia liczone są w BARACH — na M5
    okno 90 barów to 7,5 h (inna hipoteza niż 90 min). Zgodnie z prereg
    parametry pozostają bez zmian per bar; wynik M5 raportowany jako
    osobna oś czasowa, nie zamiennik M1."""
    from quantlab_research.amnesia import (
        Params,
        compute_features,
        evaluate,
        run_phase,
        split_halves,
        split_sessions,
    )

    cost_rt = DEFAULT_COSTS[symbol] if cost_rt is None else cost_rt
    sessions = split_sessions(df)
    halves = split_halves(sessions)
    p = Params()
    out: dict = {"symbol": symbol, "bar_min": bar_min, "cost_rt": cost_rt, "results": {}}
    for label, gated in (("fakeout_gated", True), ("fakeout_free", False)):
        for cm in (1.0, 2.0):
            halves_out = []
            for half in halves:
                poss = []
                for s in half:
                    f = compute_features(s, p)
                    gate = entry_gate_mask(s.ts_ms, symbol, bar_min) if gated else None
                    poss.append(run_phase(s, p, fakeout=True, f=f, entry_gate=gate))
                m, net, ts = evaluate(half, poss, cost_rt * cm)
                halves_out.append(
                    {"gross": round(m.gross, 2), "net": round(m.net, 2), "n_trades": m.n_trades}
                )
            out["results"][f"{label}_c{cm:g}"] = {"half1": halves_out[0], "half2": halves_out[1]}
    # pasywa w tych samych połowach (kryterium 'bij pasywa')
    for arm in ("AL", "AS", "flat"):
        from quantlab_research.amnesia import run_arm

        halves_out = []
        for half in halves:
            poss = run_arm(half, arm, p, cost_rt)
            m, net, ts = evaluate(half, poss, cost_rt)
            halves_out.append({"net": round(m.net, 2)})
        out["results"][arm] = {"half1": halves_out[0], "half2": halves_out[1]}
    return out


def daily_net_series(trades: list[Trade]) -> np.ndarray:
    if not trades:
        return np.zeros(0)
    days = np.array([t.ts_entry_ms // 86_400_000 for t in trades])
    vals = np.array([t.net for t in trades])
    return pd.Series(vals).groupby(days).sum().to_numpy()


def cli() -> None:
    import argparse

    ap = argparse.ArgumentParser(description="T2: metronom kierunkowy intraday")
    ap.add_argument("data_dir")
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--bar-min", type=int, required=True)
    ap.add_argument("--pattern", default="bars-*.parquet")
    ap.add_argument("--cost", type=float, default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    df = load_bars(args.data_dir, args.symbol, args.pattern)
    res = run_t2(df, args.symbol, args.bar_min, cost_rt=args.cost)
    text = json.dumps(res, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    cli()
