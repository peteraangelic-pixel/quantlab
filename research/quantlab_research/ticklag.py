"""Sekundowy lead-lag między symbolami na własnych nagraniach tickowych.

Pomysł użytkownika (2026-07-18): „znajdźcie 1–2 sygnały, które choć o kilka
sekund wyprzedzają ruchy złota/BTC/innych — agent nie powinien patrzeć na
kurs własnego symbolu, tylko na okoliczności działające z opóźnieniem".
Crossmarket (PR #11) testował lead-lag na danych DZIENNYCH makro; skala
SEKUND na tikach nie była nigdy policzona — to jest ta luka.

Metoda:
1. Siatka 1 s: ostatni mid w każdej sekundzie, forward-fill do
   ``max_stale_s``; dalej NaN (rynek zamknięty / feed martwy).
2. Predyktor: log-zwrot symbolu A za MINIONE k sekund. Cel: log-zwrot
   symbolu B za PRZYSZŁE h sekund (ściśle po chwili t — zero nakładania).
3. Korelacja Pearsona per (A→B, k, h) na wspólnych ważnych sekundach.
4. Kontrola negatywna: przesunięcia cykliczne predyktora (zachowują
   autokorelację serii, niszczą związek między seriami) → z-score
   obserwowanej korelacji na tle nulla.
5. Test ekonomiczny: wejście po stronie ask/bid (połowa medianowego
   spreadu B w każdą stronę), sygnał = znak zwrotu A powyżej progu
   kwantylowego; oczekiwana wartość netto na transakcję.

Zastrzeżenia zapisane z góry: demo-feed ma syntetyczny pricing (EURUSD
spread 0 — koszt niewiarygodny, patrz DECISIONS.md); oba symbole idą
przez tę samą agregację brokera, więc „wyprzedzenie" może być artefaktem
kolejności aktualizacji feedu — dlatego werdykt ekonomiczny liczy pełny
spread, a nie samą korelację.
"""
from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path

import numpy as np
import polars as pl

DEFAULT_TICKS = r"C:\Users\Vizua\quantlab\data\ticks"
SYMBOLS = ("XAUUSD", "EURUSD", "USDJPY", "US500", "NAS100", "BTCUSD")  # bez martwego XTIUSD
LOOKBACKS_S = (1, 5, 30)
HORIZONS_S = (1, 5, 30)
N_SHIFTS = 200
MIN_SHIFT_S = 600
SIGNAL_QUANTILE = 0.90


def load_second_grid(ticks_dir: str, symbols: tuple[str, ...] = SYMBOLS, max_stale_s: int = 10) -> dict:
    """Mid i spread na siatce 1 s per symbol (NaN gdy kwotowanie starsze niż limit)."""
    files = sorted(glob.glob(str(Path(ticks_dir) / "ticks-*.parquet")))
    if not files:
        raise FileNotFoundError(f"Brak plików ticks-*.parquet w {ticks_dir}")
    lf = (
        pl.scan_parquet(files)
        .filter(pl.col("symbol").is_in(list(symbols)))
        .with_columns(((pl.col("bid") + pl.col("ask")) / 2).alias("mid"), (pl.col("ask") - pl.col("bid")).alias("spread"), (pl.col("event_ts_ms") // 1000).alias("sec"))
        .group_by("symbol", "sec")
        .agg(pl.col("mid").last(), pl.col("spread").last())
    )
    frame = lf.collect()
    t0 = int(frame["sec"].min())
    t1 = int(frame["sec"].max())
    n = t1 - t0 + 1
    grids: dict[str, np.ndarray] = {}
    spreads: dict[str, float] = {}
    for symbol in symbols:
        sub = frame.filter(pl.col("symbol") == symbol).sort("sec")
        mid = np.full(n, np.nan)
        mid[sub["sec"].to_numpy() - t0] = sub["mid"].to_numpy()
        # forward-fill z limitem świeżości
        idx = np.arange(n)
        have = ~np.isnan(mid)
        if not have.any():
            continue
        last_seen = np.maximum.accumulate(np.where(have, idx, -1))
        filled = mid[np.maximum(last_seen, 0)]
        filled[(last_seen < 0) | (idx - last_seen > max_stale_s)] = np.nan
        grids[symbol] = filled
        spreads[symbol] = float(np.median(sub["spread"].to_numpy()))
    return {"t0": t0, "n": n, "mid": grids, "median_spread": spreads}


def _returns(mid: np.ndarray, k: int, future: bool) -> np.ndarray:
    """log-zwrot za minione k s (future=False) albo przyszłe k s (future=True),
    wyrównany tak, że element t używa wyłącznie danych <=t (przeszłość)
    albo >t (przyszłość)."""
    log_mid = np.log(mid)
    out = np.full(len(mid), np.nan)
    if future:
        out[: len(mid) - k] = log_mid[k:] - log_mid[:-k]
    else:
        out[k:] = log_mid[k:] - log_mid[:-k]
    return out


def _corr_and_null(a: np.ndarray, b: np.ndarray, rng: np.random.Generator, n_shifts: int) -> tuple[float, float, int]:
    """Korelacja + z-score względem nulla z przesunięć cyklicznych a."""
    valid = ~(np.isnan(a) | np.isnan(b))
    n = int(valid.sum())
    if n < 10_000:
        return float("nan"), float("nan"), n
    x = a[valid]
    y = b[valid]
    x = (x - x.mean()) / (x.std() + 1e-18)
    y = (y - y.mean()) / (y.std() + 1e-18)
    observed = float(np.dot(x, y) / n)
    shifts = rng.integers(MIN_SHIFT_S, n - MIN_SHIFT_S, size=n_shifts)
    null = np.array([np.dot(np.roll(x, int(s)), y) / n for s in shifts])
    sd = float(null.std())
    z = (observed - float(null.mean())) / (sd + 1e-18)
    return observed, float(z), n


def scan(grid: dict, seed: int = 42, n_shifts: int = N_SHIFTS) -> list[dict]:
    rng = np.random.default_rng(seed)
    mids = grid["mid"]
    cells = []
    past = {(s, k): _returns(mids[s], k, future=False) for s in mids for k in LOOKBACKS_S}
    future = {(s, h): _returns(mids[s], h, future=True) for s in mids for h in HORIZONS_S}
    for a in mids:
        for b in mids:
            if a == b:
                continue
            for k in LOOKBACKS_S:
                for h in HORIZONS_S:
                    corr, z, n = _corr_and_null(past[(a, k)], future[(b, h)], rng, n_shifts)
                    cells.append({"leader": a, "target": b, "lookback_s": k, "horizon_s": h, "corr": None if np.isnan(corr) else round(corr, 6), "z": None if np.isnan(z) else round(z, 2), "n_seconds": n})
    return cells


def economic_check(grid: dict, cell: dict, quantile: float = SIGNAL_QUANTILE) -> dict:
    """Oczekiwana wartość netto strategii: znak zwrotu lidera powyżej progu
    kwantylowego -> pozycja w celu na h sekund, koszt = pełny medianowy
    spread celu (wejście i wyjście po gorszej stronie)."""
    a, b = cell["leader"], cell["target"]
    k, h = cell["lookback_s"], cell["horizon_s"]
    signal = _returns(grid["mid"][a], k, future=False)
    target = _returns(grid["mid"][b], h, future=True)
    valid = ~(np.isnan(signal) | np.isnan(target))
    sig, tgt = signal[valid], target[valid]
    mid_b = grid["mid"][b][valid]
    threshold = float(np.quantile(np.abs(sig), quantile))
    active = np.abs(sig) >= threshold
    if not active.any():
        return {**cell, "trades": 0}
    direction = np.sign(sig[active])
    gross_px = direction * tgt[active] * mid_b[active]  # log-zwrot ~ zwrot; w cenie celu
    cost = grid["median_spread"][b]
    net = gross_px - cost
    return {
        **cell,
        "trades": int(active.sum()),
        "threshold_abs_logret": round(threshold, 8),
        "gross_mean_px": round(float(gross_px.mean()), 6),
        "median_spread_px": round(cost, 6),
        "net_mean_px": round(float(net.mean()), 6),
        "hit_rate": round(float((gross_px > 0).mean()), 4),
    }


def cli() -> None:
    parser = argparse.ArgumentParser(description="Sekundowy lead-lag między symbolami na tikach")
    parser.add_argument("--ticks", default=DEFAULT_TICKS)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--n-shifts", type=int, default=N_SHIFTS)
    parser.add_argument("--z-gate", type=float, default=4.5, help="próg istotności po poprawce na ~270 komórek")
    parser.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "reports" / "b3" / "ticklag.json"))
    args = parser.parse_args()

    grid = load_second_grid(args.ticks)
    print(f"siatka: {grid['n']:,} s, symbole: {sorted(grid['mid'])}, mediany spreadów: " + ", ".join(f"{s}={v:.5g}" for s, v in sorted(grid["median_spread"].items())))
    cells = scan(grid, args.seed, args.n_shifts)
    scored = [c for c in cells if c["z"] is not None]
    scored.sort(key=lambda c: -abs(c["z"]))
    significant = [c for c in scored if abs(c["z"]) >= args.z_gate]
    print(f"komórek: {len(cells)}, z |z|>={args.z_gate}: {len(significant)}")
    econ = [economic_check(grid, cell) for cell in significant[:20]]
    for row in econ:
        print(f"{row['leader']:>6} -> {row['target']:<6} k={row['lookback_s']:>2}s h={row['horizon_s']:>2}s corr {row['corr']:+.4f} z {row['z']:+7.2f} | trades {row.get('trades', 0):>6} gross {row.get('gross_mean_px', float('nan')):+.5f} net {row.get('net_mean_px', float('nan')):+.5f} (spread {row.get('median_spread_px', float('nan')):.5f})")
    payload = {"n_seconds": grid["n"], "median_spread": grid["median_spread"], "params": {"lookbacks": LOOKBACKS_S, "horizons": HORIZONS_S, "n_shifts": args.n_shifts, "z_gate": args.z_gate, "signal_quantile": SIGNAL_QUANTILE, "seed": args.seed}, "cells": cells, "economic_top": econ}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    print(f"zapisano {out}")


if __name__ == "__main__":
    cli()
