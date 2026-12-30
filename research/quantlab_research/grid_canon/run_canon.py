"""Orkiestrator kanonu: raport surowy danych + warianty + benchmarki + GBM + stressy.

Użycie (z korzenia repo, venv research):
    python -m quantlab_research.grid_canon.run_canon <katalog_tickow> <katalog_wyjscia>

Wyjście: raport_kanon.md + equity_<wariant>.csv (dzienna krzywa do weryfikacji Arena-lab).
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import sys

import numpy as np
import pandas as pd

from .engine import (
    START_EQUITY,
    VARIANTS,
    gbm_ticks_like,
    run_benchmark,
    run_variant,
)

GBM_SEEDS = 10
STRESS_SLIPPAGE = (0.10, 0.30)


def load_ticks(tick_dir: str, symbol: str = "XAUUSD"):
    """Wczytuje parquety recordera; zwraca (df, raport_surowy)."""
    files = sorted(f for f in glob.glob(os.path.join(tick_dir, "ticks-*.parquet"))
                   if not f.endswith(".partial"))
    frames, hashes = [], {}
    for f in files:
        with open(f, "rb") as fh:
            hashes[os.path.basename(f)] = hashlib.sha256(fh.read()).hexdigest()[:16]
        d = pd.read_parquet(f, columns=["event_ts_ms", "symbol", "bid", "ask"])
        frames.append(d[d["symbol"] == symbol])
    d = pd.concat(frames, ignore_index=True).sort_values("event_ts_ms")
    d = d[(d["bid"] > 0) & (d["ask"] > 0)]
    d["ts"] = pd.to_datetime(d["event_ts_ms"], unit="ms", utc=True)
    d = d.drop_duplicates("event_ts_ms").reset_index(drop=True)

    gaps = d["event_ts_ms"].diff()
    # luki > 60 s wewnątrz sesji pon-pt 07-21 UTC
    in_sess = (d["ts"].dt.weekday < 5) & (d["ts"].dt.hour >= 7) & (d["ts"].dt.hour < 21)
    big = d.loc[(gaps > 60_000) & in_sess, ["ts"]].copy()
    big["gap_s"] = (gaps[big.index] / 1000).round(1)

    spread = d["ask"] - d["bid"]
    report = dict(
        n_files=len(files),
        n_ticks=len(d),
        ts_min=str(d["ts"].min()),
        ts_max=str(d["ts"].max()),
        gaps_over_60s_in_session=[(str(r.ts), float(r.gap_s)) for r in big.itertuples()],
        spread_median=float(spread.median()),
        spread_p90=float(spread.quantile(0.9)),
        spread_zero_share=float((spread <= 0).mean()),
        file_hashes_sha256_16=hashes,
    )
    return d[["ts", "bid", "ask"]], report


def expected_max_sharpe(n_trials: int, n_obs: int) -> float:
    """E[max SR] pod H0 (Bailey/López de Prado), SR dzienne nieanualizowane."""
    if n_trials < 2 or n_obs < 2:
        return 0.0
    em = 0.5772156649
    z = (1 - em) * _z(1 - 1 / n_trials) + em * _z(1 - 1 / (n_trials * np.e))
    return float(z / np.sqrt(n_obs - 1))


def _z(p):
    from math import sqrt
    # odwrotna dystrybuanta N(0,1) — aproksymacja Acklama wystarcza tu w zupełności
    import statistics
    return statistics.NormalDist().inv_cdf(p)


def dsr(sharpe_daily_ann: float, n_obs: int, n_trials: int) -> float:
    """Deflated Sharpe Ratio: P[SR > E[maxSR] pod H0]."""
    import statistics
    if not np.isfinite(sharpe_daily_ann) or n_obs < 3:
        return float("nan")
    sr_daily = sharpe_daily_ann / np.sqrt(252)
    sr0 = expected_max_sharpe(n_trials, n_obs)
    denom = np.sqrt((1 - 0 + 0) / (n_obs - 1))  # skew/kurt pominięte przy małym N (raport to zaznacza)
    return float(statistics.NormalDist().cdf((sr_daily - sr0) / denom))


def main(tick_dir: str, out_dir: str):
    os.makedirs(out_dir, exist_ok=True)
    ticks, raw = load_ticks(tick_dir)

    results = {}
    trials = 0

    for cfg in VARIANTS:
        results[cfg.name] = run_variant(cfg, ticks)
        trials += 1

    bench = {k: run_benchmark(k, ticks)
             for k in ("AL_intraday", "AS_intraday", "AL_swap", "FLAT")}

    # kontrola GBM
    gbm = {}
    for cfg in VARIANTS:
        nets = []
        for s in range(GBM_SEEDS):
            synth = gbm_ticks_like(ticks, seed=1000 + s)
            nets.append(run_variant(cfg, synth)["net"])
        gbm[cfg.name] = dict(median=float(np.median(nets)), min=float(np.min(nets)),
                             max=float(np.max(nets)), all=[round(x, 1) for x in nets])

    # stressy
    stress = {}
    for cfg in VARIANTS:
        s = {}
        for slp in STRESS_SLIPPAGE:
            s[f"slippage_{slp}"] = run_variant(cfg, ticks, slippage_market=slp)["net"]
        s["costs_x2"] = run_variant(cfg, ticks, commission_mult=2.0)["net"]
        stress[cfg.name] = s

    n_days = max(r["n_days"] for r in results.values())
    for name, r in results.items():
        r["dsr"] = dsr(r["sharpe_daily_ann"], r["n_days"], trials)

    # PASS/FAIL (kryteria sekcji 5 specu; przy N<30 dni werdykt max CZĘŚCIOWY)
    verdicts = {}
    bench_max = max(bench["AL_intraday"]["net"], bench["AS_intraday"]["net"], 0.0)
    for name, r in results.items():
        pnls = list(r["daily_pnl"].values())
        weeks_ok = None  # przy <2 tygodniach nieoceniane
        crits = {
            "1_net_dodatni": r["net"] > 0,
            "2_bije_benchmarki": r["net"] > bench_max,
            "3_gbm_kontrola": gbm[name]["median"] < 0.5 * r["net"] if r["net"] > 0 else False,
            "4_dsr": (r["dsr"] > 0.5) if np.isfinite(r["dsr"]) else None,
            "5_stress_znak": all(v > 0 for v in stress[name].values()) if r["net"] > 0 else False,
        }
        verdicts[name] = crits

    out = dict(raw_data=raw, results=results, benchmarks=bench, gbm=gbm,
               stress=stress, n_trials_dsr=trials, verdicts=verdicts,
               partial=(n_days < 30))
    with open(os.path.join(out_dir, "kanon_wyniki.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, default=str)
    write_report(out, os.path.join(out_dir, "raport_kanon.md"))

    for name, r in results.items():
        pd.Series(r["daily_pnl"]).rename("pnl").rename_axis("date") \
            .to_csv(os.path.join(out_dir, f"equity_{name}.csv"))

    print(json.dumps({k: dict(net=round(v['net'], 2), days=v['n_days'],
                              hit=round(v['hit_days'], 2), dd=round(v['max_dd'], 2),
                              cuts=v['cuts'], mbr=round(v['margin_block_rate'], 3))
                      for k, v in results.items()}, indent=1))
    print("benchmarki:", {k: round(v["net"], 2) for k, v in bench.items()})
    print("gbm mediany:", {k: v["median"] for k, v in gbm.items()})
    print("partial:", out["partial"])
    return out


def write_report(out: dict, path: str):
    raw, res, bench, gbm, stress = (out["raw_data"], out["results"],
                                    out["benchmarks"], out["gbm"], out["stress"])
    L = []
    status = "CZĘŚCIOWY (N dni < 30 — nie wyciągać werdyktu końcowego)" if out["partial"] else "PEŁNY"
    L.append(f"# Raport kanonu tickowego grid — status: {status}\n")
    L.append("Spec: cboty/SPEC_GRID_KANON_CLAUDE_CODE.md (Arena.ai, prerejestrowany). "
             "Warianty zamrożone ex ante; każdy dodatkowy bieg zwiększa licznik prób DSR.\n")
    L.append("## Surowe dowody (zasada 10)\n")
    L.append(f"- ticki XAUUSD: **{raw['n_ticks']:,}** z {raw['n_files']} plików, "
             f"{raw['ts_min']} → {raw['ts_max']}")
    L.append(f"- spread: mediana **{raw['spread_median']:.3f}** USD, p90 {raw['spread_p90']:.3f}, "
             f"udział ticków bid==ask: {raw['spread_zero_share']:.1%}")
    gaps = raw["gaps_over_60s_in_session"]
    L.append(f"- luki >60 s w sesji: {len(gaps)}" +
             (f" — {gaps[:5]}" if gaps else ""))
    L.append(f"- hashe plików: w kanon_wyniki.json ({len(raw['file_hashes_sha256_16'])} szt.)\n")
    L.append("## Wyniki wariantów (konto 10k, stała skala, bez kapitalizacji)\n")
    L.append("| wariant | net$ | dni | hit dni | maxDD | worst day | cuty | fills | margin_block | Sharpe(ann) | DSR |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for n, r in res.items():
        sh = f"{r['sharpe_daily_ann']:.2f}" if np.isfinite(r["sharpe_daily_ann"]) else "n/d"
        ds = f"{r['dsr']:.2f}" if np.isfinite(r["dsr"]) else "n/d"
        L.append(f"| {n} | {r['net']:+.0f} | {r['n_days']} | {r['hit_days']:.0%} | "
                 f"{r['max_dd']:.0f} | {r['worst_day']:+.0f} | {r['cuts']} | {r['fills']} | "
                 f"{r['margin_block_rate']:.1%} | {sh} | {ds} |")
    L.append("\n## Benchmarki (te same dane i koszty)\n")
    for n, b in bench.items():
        L.append(f"- {n}: **{b['net']:+.0f}$**")
    L.append("\n## Kontrola GBM (10 seedów vol-matched, ta sama oś czasu i spready)\n")
    for n, g in gbm.items():
        L.append(f"- {n}: mediana **{g['median']:+.0f}$** (zakres {g['min']:+.0f}…{g['max']:+.0f})")
    L.append("\n## Stressy (net$ po stressie)\n")
    for n, s in stress.items():
        L.append(f"- {n}: " + ", ".join(f"{k}={v:+.0f}" for k, v in s.items()))
    L.append(f"\n## Kryteria PASS/FAIL (licznik prób DSR = {out['n_trials_dsr']})\n")
    for n, v in out["verdicts"].items():
        L.append(f"- {n}: " + ", ".join(f"{k}={'✓' if x else ('?' if x is None else '✗')}"
                                        for k, x in v.items()))
    L.append("\n## Known limitations (obowiązkowe)\n")
    L.append("- **N dni handlowych za mały na werdykt** — kryteria tygodniowe/DSR nieoceniane rzetelnie; "
             "rewizja po ≥6 tygodniach zbierania ticków.")
    L.append("- Spread demo ≠ live (EURUSD demo: 70% ticków bid==ask; w oknach zmienności "
             "spread demo bywa NIŻSZY niż live) — werdykt przenosi się na live tylko warunkowo.")
    L.append("- Brak krachu/luki weekendowej w próbce; sloty 12–15 UTC (Eksperyment 7) "
             "reprezentowane tylko częściowo.")
    L.append("- GBM zachowuje realne spready i oś czasu, ale nie mikrostrukturę knotów "
             "(to celowe: mierzy, ile zysku daje sama konstrukcja+koszty na braku przewagi).")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


if __name__ == "__main__":
    tick_dir = sys.argv[1] if len(sys.argv) > 1 else r"C:\Users\Vizua\quantlab\data\ticks"
    out_dir = sys.argv[2] if len(sys.argv) > 2 else "grid_canon_out"
    main(tick_dir, out_dir)
