"""Formalny werdykt Etapu 2: czy selekcja strategii niesie informację
(walk-forward + deflated Sharpe), czy jest loterią — na PEŁNEJ próbce
własnych ticków (nie czekamy do 28.07; decyzja sesji 2026-07-17).

Hipoteza (ex ante): top-K trend_followerów po Sharpe IS ma OOS lepszy niż
losowa kontrola K, średni Spearman rang IS↔OOS > 0.2 i DSR spuli OOS > 0.95.
Kryteria zapisane PRZED uruchomieniem; niespełnienie któregokolwiek =
BRAK dowodu sygnału (maszyneria != edge).

Kontrola negatywna: te same obliczenia po wspólnej permutacji wierszy
macierzy zwrotów (niszczy strukturę czasową, zachowuje przekrojową
strukturę kosztów) — rank corr i przewaga selekcji muszą spaść do ~0,
inaczej harness mierzy przeciek, nie sygnał.

Uruchom (z korzenia repo):
    python -m quantlab_research.run_stage2_verdict data/ticks XAUUSD
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict

import numpy as np
import polars as pl

from quantlab_research.backtest import SPECS, ExecParams, run
from quantlab_research.reselection import run_reselection
from quantlab_research.strategies import trend_follower
from quantlab_research.ticks import load_ticks

#: Okres agregacji zwrotów (ms) — 30 min: >> max_hold, wystarczy okresów.
PERIOD_MS = 30 * 60_000
N_STRATEGIES = 400
SEED = 42

#: Parametry harnessu reselekcji (okresy 30-minutowe).
IS_WINDOW = 60   # 30 h in-sample
OOS_WINDOW = 20  # 10 h out-of-sample
EMBARGO = 2      # 1 h — pokrywa max_hold_ms każdej strategii
N_SELECT = 20

#: Progi werdyktu — ustalone ex ante, patrz docstring.
MIN_RANK_CORR = 0.2
MIN_DSR = 0.95


def sample_population(rng: np.random.Generator, n: int) -> list[dict]:
    """Losowa populacja "osobowości" trend_followera: osie odwaga/cierpliwość
    log-uniform w szerokich, ale fizycznie sensownych zakresach."""
    out = []
    for _ in range(n):
        out.append(
            {
                "lots": 1.0,
                "lookback_ms": int(10 ** rng.uniform(3.0, 5.08)),  # 1 s – 2 min
                "enter_bp": float(10 ** rng.uniform(0.0, 1.48)),   # 1 – 30 bp
                "trail_bp": float(10 ** rng.uniform(0.0, 1.48)),
                "max_hold_ms": int(10 ** rng.uniform(4.0, 6.26)),  # 10 s – 30 min
                "cooldown_ms": int(rng.uniform(0, 60_000)),
            }
        )
    return out


def equity_on_grid(ticks: list[dict], params: dict, symbol: str, grid: np.ndarray) -> np.ndarray:
    """Backtest jednej strategii; equity próbkowane schodkowo na siatce."""
    result = run(ticks, trend_follower(**params), SPECS[symbol], ExecParams())
    eq = result.equity
    if eq.height == 0:
        return np.zeros(len(grid))
    ts = eq["ts_ms"].to_numpy()
    val = eq["equity"].to_numpy()
    idx = np.searchsorted(ts, grid, side="right") - 1
    out = np.where(idx >= 0, val[np.clip(idx, 0, None)], 0.0)
    return out


# Współdzielone przez workery multiprocessing (wzorzec z arena.py).
_TICKS: list[dict] = []
_GRID: np.ndarray | None = None
_SYMBOL = ""


def _init_worker(ticks: list[dict], grid: np.ndarray, symbol: str) -> None:
    global _TICKS, _GRID, _SYMBOL
    _TICKS, _GRID, _SYMBOL = ticks, grid, symbol


def _worker(params: dict) -> np.ndarray:
    return equity_on_grid(_TICKS, params, _SYMBOL, _GRID)


def build_returns_matrix(
    ticks: list[dict], population: list[dict], symbol: str, processes: int | None = None
) -> np.ndarray:
    t0 = ticks[0]["recv_ts_ms"]
    t1 = ticks[-1]["recv_ts_ms"]
    grid = np.arange(t0, t1, PERIOD_MS, dtype=np.int64)
    if processes == 0:
        _init_worker(ticks, grid, symbol)
        curves = [_worker(p) for p in population]
    else:
        import multiprocessing

        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool(processes, initializer=_init_worker, initargs=(ticks, grid, symbol)) as pool:
            curves = pool.map(_worker, population)
    equity = np.stack(curves, axis=1)  # (T+1, N)
    return np.diff(equity, axis=0)  # zwroty USD per okres


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    data_dir = args[0] if args else "data/ticks"
    symbol = args[1] if len(args) > 1 else "XAUUSD"

    df = load_ticks(data_dir).filter(pl.col("symbol") == symbol)
    ticks = list(df.iter_rows(named=True))
    span_h = (ticks[-1]["recv_ts_ms"] - ticks[0]["recv_ts_ms"]) / 3_600_000
    print(f"{symbol}: {len(ticks)} ticków, {span_h:.1f} h próbki")

    rng = np.random.default_rng(SEED)
    population = sample_population(rng, N_STRATEGIES)
    r = build_returns_matrix(ticks, population, symbol)
    print(f"macierz zwrotów: {r.shape[0]} okresów x {r.shape[1]} strategii")

    res = run_reselection(
        r, is_window=IS_WINDOW, oos_window=OOS_WINDOW,
        n_select=N_SELECT, embargo=EMBARGO, seed=SEED,
    )
    # Kontrola negatywna: wspólna permutacja wierszy (niszczy czas).
    perm = np.random.default_rng(SEED + 1).permutation(r.shape[0])
    res_perm = run_reselection(
        r[perm], is_window=IS_WINDOW, oos_window=OOS_WINDOW,
        n_select=N_SELECT, embargo=EMBARGO, seed=SEED,
    )

    signal = (
        res.is_oos_rank_corr > MIN_RANK_CORR
        and res.selected_beats_random
        and res.deflated_sharpe > MIN_DSR
    )
    verdict = (
        "SYGNAL: selekcja niesie informacje po kosztach (kryteria ex ante spelnione)"
        if signal
        else "BRAK dowodu sygnalu: selekcja walk-forward na tej probce nie bije kontroli "
        "wg kryteriow ex ante (corr>0.2 i DSR>0.95 i selekcja>losowa)"
    )
    line = {
        "kind": "stage2_verdict_reselection",
        "symbol": symbol,
        "data_hours": round(span_h, 1),
        "n_ticks": len(ticks),
        "population": {"n": N_STRATEGIES, "family": "trend_follower", "seed": SEED},
        "period_min": PERIOD_MS // 60_000,
        "harness": {
            "is_window": IS_WINDOW, "oos_window": OOS_WINDOW,
            "embargo": EMBARGO, "n_select": N_SELECT,
        },
        "criteria_ex_ante": {
            "min_rank_corr": MIN_RANK_CORR, "min_dsr": MIN_DSR,
            "selected_beats_random": True,
        },
        "result": asdict(res),
        "control_permuted": asdict(res_perm),
        "verdict": verdict,
    }
    print(json.dumps(line, ensure_ascii=False, indent=2))
    print("\n--- linia do research/experiments.jsonl ---")
    print(json.dumps(line, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
