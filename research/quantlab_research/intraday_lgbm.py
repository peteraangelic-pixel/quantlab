"""T1 Etapu 2 intraday: baseline LGBM na barach M5/M15 (prereg 2026-07-19).

Adapter barów backfillu (bid OHLC + tick_volume) do schematu cech Etapu 2
(features.py): ask syntetyczny = bid + spread kanoniczny (DEFAULT_COSTS —
pełny RT = spread), więc etykieta label_long/short pozostaje WYKONYWALNA
(spread wliczony w samą etykietę). Model i protokół identyczne z
baseline_lgbm.py (LGB_PARAMS, walk_forward z embargiem >= horyzont,
IC Spearman + decyle netto), tylko źródło barów inne — baseline_lgbm.py
zostaje nietknięty jako kontrola historyczna.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl
from scipy.stats import spearmanr

from quantlab_research.amnesia import DEFAULT_COSTS
from quantlab_research.baseline_lgbm import LGB_PARAMS, commission_ret
from quantlab_research.features import add_features, add_label, feature_columns
from quantlab_research.walkforward import walk_forward


def bars_to_feature_frame(df_bars, symbol: str) -> pl.DataFrame:
    """pandas bary backfillu → polars w schemacie make_bars()."""
    spread = DEFAULT_COSTS[symbol]
    df = pl.from_pandas(df_bars).with_columns(
        symbol=pl.lit(symbol),
        ts=pl.from_epoch("ts_ms", time_unit="ms").dt.replace_time_zone("UTC"),
        bid_last=pl.col("close"),
        ask_last=pl.col("close") + spread,
        mid_last=pl.col("close") + spread / 2,
        mid_high=pl.col("high") + spread / 2,
        mid_low=pl.col("low") + spread / 2,
        spread_mean=pl.lit(float(spread)),
        n_ticks=pl.col("tick_volume"),
    )
    return df.drop("ts_ms", "open", "high", "low", "close", "tick_volume")


def build_dataset_bars(df_bars, symbol: str, horizon: int) -> pl.DataFrame:
    from quantlab_research.vol_windows import add_vol_window_feature

    bars = add_vol_window_feature(bars_to_feature_frame(df_bars, symbol))
    return add_label(add_features(bars), horizon).drop_nulls()


def run_intraday_baseline(
    data_dir: str,
    pattern: str,
    symbol: str,
    bar_min: int,
    horizon: int = 12,
    out_path: str | None = None,
) -> dict:
    from quantlab_research.intraday_metronome import load_bars

    df_bars = load_bars(data_dir, symbol, pattern)
    df = build_dataset_bars(df_bars, symbol, horizon)
    cols = feature_columns(df)
    bars_per_year = int(260 * 24 * 60 / bar_min)
    train_size, test_size = bars_per_year, bars_per_year // 3
    folds = walk_forward(len(df), train_size, test_size, embargo=horizon)
    comm = commission_ret(symbol, float(df["mid_last"].median()))
    x = df.select(cols).to_numpy()
    y = df["fwd_mid_ret"].to_numpy()
    label_long = df["label_long"].to_numpy()
    label_short = df["label_short"].to_numpy()

    import lightgbm as lgb

    fold_rows = []
    for i, f in enumerate(folds):
        tr, te = np.array(f.train), np.array(f.test)
        model = lgb.train(LGB_PARAMS, lgb.Dataset(x[tr], y[tr]), num_boost_round=200)
        pred = model.predict(x[te])
        ic = spearmanr(pred, y[te]).statistic
        q_hi, q_lo = np.quantile(pred, 0.9), np.quantile(pred, 0.1)
        fold_rows.append(
            {
                "fold": i,
                "ic": round(float(ic), 4),
                "hit": round(float(np.mean(np.sign(pred) == np.sign(y[te]))), 4),
                "net_long_top10%": round(float(np.mean(label_long[te][pred >= q_hi])) - comm, 6),
                "net_short_bot10%": round(float(np.mean(label_short[te][pred <= q_lo])) - comm, 6),
            }
        )
    ics = [r["ic"] for r in fold_rows]
    half = len(fold_rows) // 2
    result = {
        "symbol": symbol,
        "bar_min": bar_min,
        "horizon": horizon,
        "n_bars": len(df),
        "n_folds": len(folds),
        "commission_ret_rt": comm,
        "ic_mean": round(float(np.mean(ics)), 4) if ics else None,
        "ic_pos_frac_h1": round(float(np.mean([ic > 0 for ic in ics[:half]])), 3) if half else None,
        "ic_pos_frac_h2": round(float(np.mean([ic > 0 for ic in ics[half:]])), 3) if half else None,
        "net_long_mean": round(float(np.mean([r["net_long_top10%"] for r in fold_rows])), 6) if fold_rows else None,
        "net_short_mean": round(float(np.mean([r["net_short_bot10%"] for r in fold_rows])), 6) if fold_rows else None,
        "folds": fold_rows,
    }
    if out_path:
        Path(out_path).write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


if __name__ == "__main__":
    import sys

    res = run_intraday_baseline(sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), out_path=sys.argv[5] if len(sys.argv) > 5 else None)
    print(json.dumps({k: v for k, v in res.items() if k != "folds"}, indent=2))
