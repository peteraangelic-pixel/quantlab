"""Analiza cech międzyrynkowych XAUUSD vs makro FRED (Etap 3, przebieg badawczy).

Dla każdego sygnału makro (DXY, VIX, realne/nominalne rentowności, breakeven)
liczy: najsilniejszą korelację lead-lag przy lag>=1 (potencjalnie handlowalną),
jej stabilność w podokresach pre/post-2022 oraz p-value Grangera w obu
kierunkach. Wynik ląduje w research/experiments.jsonl.

Wyrównanie DZIENNE: złoto = ostatnie zamknięcie H1 na daną DATĘ UTC (proste,
spójne cadence dla lead-lag; subtelność "NY close vs północ UTC" z gold-ai-
trader/session_calendar dotyczy korelacji RÓWNOCZESNEJ dwóch serii złota —
tu badamy lagi, a lag 0 i tak jest nieHandlowalny). To przebieg eksploracyjny:
p-value = ranking, nie dowód; werdykt dopiero po walk-forward OOS.

Uruchom: python -m quantlab_research.run_crossmarket
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pandas as pd
import polars as pl

from quantlab_research.crossmarket import (
    best_positive_lag,
    granger_both_directions,
    lead_lag_correlation,
    subperiod_stability,
    to_stationary,
)
from quantlab_research.fred import fetch_series
from quantlab_research.history import load_dukascopy_h1

# Sygnały makro i ich transformacja stacjonaryzująca (poziomy -> zmiany).
SIGNALS = {
    "DTWEXBGS": "diff",  # Broad Dollar Index (proxy DXY)
    "VIXCLS": "diff",  # VIX
    "DFII10": "diff",  # 10Y realna rentowność (TIPS)
    "DGS10": "diff",  # 10Y nominalna
    "DGS2": "diff",  # 2Y nominalna
    "T10YIE": "diff",  # 10Y breakeven inflacji
}

GOLD_DIR = Path("C:/msys64/home/Vizua/cTrader/data/dukascopy")
EXPERIMENTS = Path(__file__).resolve().parent.parent / "experiments.jsonl"


def gold_daily_log_returns(data_dir: Path = GOLD_DIR) -> pd.Series:
    """Dzienne log-zwroty XAUUSD: ostatnie zamknięcie H1 per data UTC,
    z train (2004-2021) + oos (2022+) sklejonych. Zwraca pd.Series (UTC)."""
    train = load_dukascopy_h1(data_dir / "xauusd_h1_bid.csv").filter(
        pl.col("ts_ms") < 1_640_995_200_000
    )
    oos = load_dukascopy_h1(data_dir / "xauusd-h1-bid-2022-01-01-2026-07-10_loader.csv")
    bars = pl.concat([train, oos], how="vertical").sort("ts_ms")
    daily = (
        bars.with_columns(date=(pl.col("ts_ms") // 86_400_000))
        .group_by("date")
        .agg(close=pl.col("close").last())
        .sort("date")
    )
    idx = pd.to_datetime(daily["date"].to_numpy() * 86_400_000, unit="ms", utc=True)
    close = pd.Series(daily["close"].to_numpy(), index=idx, name="XAUUSD")
    return to_stationary(close, "log_return")


def analyze() -> list[dict]:
    gold = gold_daily_log_returns()
    rows: list[dict] = []
    for sid, method in SIGNALS.items():
        raw = fetch_series(sid)
        sig = to_stationary(raw, method)  # type: ignore[arg-type]
        try:
            table = lead_lag_correlation(sig, gold, max_lag=10, min_observations=200)
        except ValueError as e:
            rows.append({"signal": sid, "error": str(e)})
            continue
        best = best_positive_lag(table)
        contemp = float(table.loc[table["lag"] == 0, "corr"].iloc[0])
        sub = subperiod_stability(sig, gold, max_lag=10, min_observations=100)
        pre = best_positive_lag(sub["pre"])
        post = best_positive_lag(sub["post"])
        granger = granger_both_directions(sig, gold, max_lag=5)
        rows.append(
            {
                "signal": sid,
                "contemp_corr": round(contemp, 4),
                "best_lag": best["lag"],
                "best_lag_corr": round(best["corr"], 4),
                "n": best["n"],
                "pre2022_lag_corr": round(pre["corr"], 4),
                "post2022_lag_corr": round(post["corr"], 4),
                "granger_sig_to_gold_min_p": round(
                    min(granger["signal_to_target"].values()), 5
                ),
                "granger_gold_to_sig_min_p": round(
                    min(granger["target_to_signal"].values()), 5
                ),
            }
        )
    return rows


def main() -> int:
    t0 = time.time()
    rows = analyze()
    print(
        f"{'sygnał':10} {'corr0':>7} {'bestlag':>8} {'corr':>8} {'pre':>8} "
        f"{'post':>8} {'G:s>g':>8} {'G:g>s':>8} {'n':>6}"
    )
    for r in rows:
        if "error" in r:
            print(f"{r['signal']:10} BŁĄD: {r['error']}")
            continue
        print(
            f"{r['signal']:10} {r['contemp_corr']:>7.3f} {r['best_lag']:>8} "
            f"{r['best_lag_corr']:>8.3f} {r['pre2022_lag_corr']:>8.3f} "
            f"{r['post2022_lag_corr']:>8.3f} {r['granger_sig_to_gold_min_p']:>8.4f} "
            f"{r['granger_gold_to_sig_min_p']:>8.4f} {r['n']:>6}"
        )
    entry = {
        "ts": int(t0),
        "kind": "crossmarket_lead_lag_granger",
        "target": "XAUUSD_daily_logret",
        "note": (
            "Eksploracja: p-value=ranking nie dowód (wielokrotne porównania); "
            "lag>=1 potencjalnie handlowalny; werdykt po walk-forward OOS."
        ),
        "results": [r for r in rows if "error" not in r],
    }
    with EXPERIMENTS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print(f"\nZapisano do {EXPERIMENTS.name} ({time.time() - t0:.1f} s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
