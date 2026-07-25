"""Orchestrator breakout_lab: przeglad timeframe'ow (m1..h4) na miesiacach TRAIN,
walidacja OOS (w tym miesiace spadkowe = test long+short), kontrola GBM,
benchmark buy&hold. Protokol anty-overfitting: MALY, z gory ustalony zestaw prob.

Uruchomienie (z korzenia repo, venv research):
    PYTHONPATH=research PYTHONUTF8=1 python -m quantlab_research.breakout_lab.run_lab <kat_parquet> <kat_wyj>
"""

from __future__ import annotations

import json
import os
import sys
import time

import numpy as np
import pandas as pd

from quantlab_research.breakout_lab import engine as E

# Miesiace: caly 2025 do wyboru parametrow (TRAIN), 2026 + koniec 2025 OOS.
TRAIN = ["2025-02", "2025-05", "2025-07", "2025-09"]     # range, range, mild-down, up
OOS = ["2025-11", "2025-12", "2026-01", "2026-03", "2026-06"]  # up, range, up, DOWN, DOWN
REGIME = {"2025-02": "range", "2025-05": "range", "2025-07": "mild-down", "2025-09": "up",
          "2025-11": "up", "2025-12": "range", "2026-01": "up", "2026-03": "DOWN", "2026-06": "DOWN"}

TIMEFRAMES = ["m1", "m5", "m15", "h1", "h2", "h4"]

# Baza (konserwatywna; NIE stroimy ryzyka do 40-55% jak przeuczone sety Best):
BASE = dict(donchian_n=20, atr_n=14, sl_atr=2.0, trail_atr=2.5,
            be_trigger_atr=1.0, be_lock_atr=0.1, risk_frac=0.01,
            max_positions=1, both_sides=True, session_only=True,
            flat_overnight=True, cooldown_bars=1, slippage_stop=0.05)


def load_month(pq_dir, mo):
    df = pd.read_parquet(os.path.join(pq_dir, f"XAUUSD_ticks_{mo}.parquet"))
    df["ts"] = pd.to_datetime(df["timestamp_ms"], unit="ms", utc=True)
    return df[["ts", "bid", "ask"]].sort_values("ts").reset_index(drop=True)


def run_cfg(mo_ticks, tf, **over):
    kw = dict(BASE)
    kw.update(over)
    cfg = E.StratCfg(name=tf, tf=tf, **kw)
    return E.run_strategy(cfg, mo_ticks)


def slim(r):
    return {k: r[k] for k in ("net", "roi", "n_trades", "win_rate", "max_dd",
                              "net_long", "net_short", "n_long", "n_short", "blown")}


def main():
    pq_dir = sys.argv[1]
    out_dir = sys.argv[2]
    os.makedirs(out_dir, exist_ok=True)
    log = open(os.path.join(out_dir, "run.log"), "w", encoding="utf-8")

    def say(*a):
        s = " ".join(str(x) for x in a)
        print(s, flush=True)
        log.write(s + "\n"); log.flush()

    t_start = time.time()
    results = {"base": BASE, "train": {}, "oos": {}, "gbm": {}, "buyhold": {}}

    # cache zaladowanych miesiecy
    cache = {}
    def get(mo):
        if mo not in cache:
            cache[mo] = load_month(pq_dir, mo)
        return cache[mo]

    # ---------- STAGE A: przeglad timeframe na TRAIN ----------
    say("=== STAGE A: timeframe sweep na TRAIN ===")
    for tf in TIMEFRAMES:
        results["train"][tf] = {}
        for mo in TRAIN:
            t0 = time.time()
            r = run_cfg(get(mo), tf)
            results["train"][tf][mo] = slim(r)
            say(f"[A] {tf} {mo} ({REGIME[mo]}): roi={r['roi']:+6.1f}% tr={r['n_trades']:3d} "
                f"wr={r['win_rate']:.0%} DD={r['max_dd']:+.0f} "
                f"L={r['net_long']:+.0f} S={r['net_short']:+.0f}  [{time.time()-t0:.0f}s]")

    # robustny wybor tf: mediana ROI po TRAIN, tiebreak = najgorszy miesiac
    tf_score = {}
    for tf in TIMEFRAMES:
        rois = [results["train"][tf][mo]["roi"] for mo in TRAIN]
        tf_score[tf] = (float(np.median(rois)), float(np.min(rois)), float(np.sum(rois)))
    best_tf = max(TIMEFRAMES, key=lambda tf: (tf_score[tf][0], tf_score[tf][1]))
    results["tf_score"] = tf_score
    results["best_tf"] = best_tf
    say(f"\nTF score (median, min, sum ROI po TRAIN): "
        + ", ".join(f"{tf}:{tf_score[tf][0]:+.1f}/{tf_score[tf][1]:+.1f}/{tf_score[tf][2]:+.1f}" for tf in TIMEFRAMES))
    say(f"=> best_tf = {best_tf}\n")

    # ---------- STAGE B: OOS na wybranym tf ----------
    say(f"=== STAGE B: OOS na tf={best_tf} (long+short) + warianty ===")
    for mo in OOS:
        t0 = time.time()
        r = run_cfg(get(mo), best_tf)                       # long+short
        rl = run_cfg(get(mo), best_tf, both_sides=False)    # tylko long (dowod wartosci shortow)
        rs = run_cfg(get(mo), best_tf, scalp=True)          # + scalp
        bh = E.run_buyhold(get(mo))
        results["oos"][mo] = {"ls": slim(r), "long_only": slim(rl), "scalp": slim(rs),
                              "regime": REGIME[mo]}
        results["buyhold"][mo] = bh["roi"]
        say(f"[B] {best_tf} {mo} ({REGIME[mo]}): LS roi={r['roi']:+6.1f}% (L{r['net_long']:+.0f}/S{r['net_short']:+.0f}) "
            f"| longOnly={rl['roi']:+.1f}% | scalp={rs['roi']:+.1f}% | BH={bh['roi']:+.1f}%  [{time.time()-t0:.0f}s]")

    # ---------- STAGE C: kontrola GBM na 2 reprezentatywnych OOS ----------
    say(f"\n=== STAGE C: kontrola GBM (szum vol-matched) na tf={best_tf} ===")
    for mo in ["2025-11", "2026-03"]:
        real = run_cfg(get(mo), best_tf)["roi"]
        gbm_rois = []
        for seed in range(5):
            synth = E.gbm_ticks_like(get(mo), seed)
            gr = run_cfg(synth, best_tf)
            gbm_rois.append(gr["roi"])
        results["gbm"][mo] = {"real": real, "gbm": gbm_rois,
                              "gbm_median": float(np.median(gbm_rois))}
        say(f"[C] {mo}: real={real:+.1f}% vs GBM median={np.median(gbm_rois):+.1f}% {[round(x,1) for x in gbm_rois]}")

    results["elapsed_s"] = time.time() - t_start
    with open(os.path.join(out_dir, "lab_results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    say(f"\nGOTOWE w {results['elapsed_s']:.0f}s -> {os.path.join(out_dir,'lab_results.json')}")


if __name__ == "__main__":
    main()
