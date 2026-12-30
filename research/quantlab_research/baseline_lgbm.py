"""Baseline Etapu 2: LightGBM na cechach mikrostrukturalnych, walk-forward.

Pytanie badawcze (jedyne, jakie zadajemy): czy istnieje JAKIKOLWIEK sygnał
po kosztach? Model przewiduje fwd_mid_ret; ocena jest jednak WYKONYWALNA:
sygnał long realizuje label_long (kupno po ask, sprzedaż po bid), short —
label_short, oba minus prowizja. Metryki per fold:

- IC (Spearman) predykcji vs fwd_mid_ret — czy w ogóle jest korelacja;
- hit-rate znaku;
- średni zwrot netto decyli skrajnych (top = long, bottom = short).

Każde uruchomienie dopisuje wpis do research/experiments.jsonl —
rejestr eksperymentów liczy KAŻDĄ próbę (deflated Sharpe, DECISIONS.md).

Użycie (z katalogu research/):
    python -m quantlab_research.baseline_lgbm [data_dir] [symbol]
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import lightgbm as lgb
import numpy as np
import polars as pl
from scipy.stats import spearmanr

from .features import build_dataset, feature_columns
from .ticks import load_ticks
from .walkforward import walk_forward

EXPERIMENTS_LOG = Path(__file__).resolve().parent.parent / "experiments.jsonl"

LGB_PARAMS = {
    "objective": "regression",
    "metric": "l2",
    "num_leaves": 31,
    "learning_rate": 0.05,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "min_data_in_leaf": 200,
    "verbosity": -1,
    "seed": 7,
}


def commission_ret(symbol: str, mid: float) -> float:
    """Prowizja round-trip w jednostkach zwrotu log (przybliżenie)."""
    from .backtest import SPECS

    spec = SPECS[symbol]
    return 2 * spec.commission_per_lot_side / (spec.contract_size * mid)


def run_baseline(
    data_dir: str = "../data/ticks",
    symbol: str = "XAUUSD",
    every: str = "1s",
    horizon: int = 30,
    train_size: int = 20_000,
    test_size: int = 5_000,
    hypothesis: str = "cechy mikrostrukturalne 1s przewidują zwrot mid "
    "na horyzoncie 30 barów lepiej niż koszty",
) -> dict:
    df = build_dataset(load_ticks(data_dir), symbol, every, horizon)
    cols = feature_columns(df)
    folds = walk_forward(len(df), train_size, test_size, embargo=horizon)
    print(f"{symbol}: {len(df)} barów ({every}), {len(cols)} cech, "
          f"{len(folds)} foldów walk-forward (embargo={horizon})")
    if not folds:
        print("ZA MAŁO DANYCH na choć jeden fold — wróć po dłuższym nagraniu.")

    comm = commission_ret(symbol, float(df["mid_last"].median()))
    x = df.select(cols).to_numpy()
    y = df["fwd_mid_ret"].to_numpy()
    label_long = df["label_long"].to_numpy()
    label_short = df["label_short"].to_numpy()

    fold_rows = []
    for i, f in enumerate(folds):
        tr, te = np.array(f.train), np.array(f.test)
        model = lgb.train(LGB_PARAMS, lgb.Dataset(x[tr], y[tr]), num_boost_round=200)
        pred = model.predict(x[te])
        ic = spearmanr(pred, y[te]).statistic
        hit = float(np.mean(np.sign(pred) == np.sign(y[te])))
        q_hi, q_lo = np.quantile(pred, 0.9), np.quantile(pred, 0.1)
        net_long = float(np.mean(label_long[te][pred >= q_hi])) - comm
        net_short = float(np.mean(label_short[te][pred <= q_lo])) - comm
        fold_rows.append(
            {"fold": i, "ic": round(float(ic), 4), "hit": round(hit, 4),
             "net_long_top10%": round(net_long, 6),
             "net_short_bot10%": round(net_short, 6)}
        )
        print(fold_rows[-1])

    result = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git": subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True,
        ).stdout.strip(),
        "hypothesis": hypothesis,
        "symbol": symbol, "every": every, "horizon": horizon,
        "n_bars": len(df), "n_features": len(cols), "n_folds": len(folds),
        "commission_ret_rt": comm,
        "folds": fold_rows,
        "ic_mean": round(float(np.mean([r["ic"] for r in fold_rows])), 4)
        if fold_rows else None,
    }
    with EXPERIMENTS_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(result, ensure_ascii=False) + "\n")
    print(f"\nIC średnie: {result['ic_mean']}; zapisano do {EXPERIMENTS_LOG.name}")
    return result


if __name__ == "__main__":
    run_baseline(*sys.argv[1:])
