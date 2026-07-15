"""Walidacja backtestera na REALNYCH nagranych tickach (Etap 1, ROADMAP).

Dwa sanity-checki na prawdziwych danych (odpowiedniki testów syntetycznych,
tu z żywym, zmiennym spreadem):

1. buy&hold — net PnL musi równać się ruchowi ceny minus spread+prowizja;
2. wiązka strategii losowych — gross PnL (mid-to-mid) ma oscylować wokół
   zera, a net PnL systematycznie ~ -koszty. Na trendujących danych
   pojedynczy seed może wyjść dodatnio brutto — dlatego wiązka i mediana.

Użycie (z katalogu research/):
    python -m quantlab_research.validate_backtest [data_dir] [symbol]
"""

from __future__ import annotations

import sys

import polars as pl

from .backtest import SPECS, ExecParams, run
from .strategies import buy_and_hold, random_flipper
from .ticks import load_ticks


def validate(data_dir: str = "../data/ticks", symbol: str = "XAUUSD") -> None:
    spec = SPECS[symbol]
    df = load_ticks(data_dir).filter(pl.col("symbol") == symbol)
    ticks = list(df.iter_rows(named=True))
    print(f"{symbol}: {len(ticks)} ticków, kontrakt {spec.contract_size}, "
          f"prowizja {spec.commission_per_lot_side}/lot/stronę")

    ep = ExecParams(latency_ms=150, slippage=0.0)

    # 1. Buy & hold: net == ruch ceny minus koszty.
    r = run(ticks, buy_and_hold(1.0), spec, ep)
    first_fill = r.fills["price"][0]
    last_bid = next(
        row["bid"] for row in reversed(ticks) if row["bid"] is not None
    )
    expected = (last_bid - first_fill) * spec.contract_size - r.summary["commission"]
    print("\n[buy&hold 1 lot]")
    print(f"  net_pnl   = {r.summary['net_pnl']:+.2f}")
    print(f"  oczekiwane= {expected:+.2f}  (last_bid - fill_ask)*rozmiar - prowizja")
    diff = abs(r.summary["net_pnl"] - expected)
    print(f"  różnica   = {diff:.6f}  {'OK' if diff < 0.01 else 'BŁĄD!'}")

    # 2. Wiązka strategii losowych: gross ~ 0, net ~ -koszty.
    print("\n[random_flipper, 10 seedów, flip_prob=0.002]")
    rows = []
    for seed in range(10):
        r = run(ticks, random_flipper(1.0, flip_prob=0.002, seed=seed), spec, ep)
        s = r.summary
        rows.append(
            {
                "seed": seed,
                "n_fills": s["n_fills"],
                "gross": round(s["gross_pnl"], 2),
                "koszty": round(s["commission"] + s["spread_cost"] + s["slippage_cost"], 2),
                "net": round(s["net_pnl"], 2),
            }
        )
    tbl = pl.DataFrame(rows)
    print(tbl)
    med_gross = tbl["gross"].median()
    med_costs = tbl["koszty"].median()
    print(f"  mediana gross = {med_gross:+.2f} (oczekiwane ~0, szum losowy)")
    print(f"  mediana kosztów = {med_costs:.2f}, mediana net = {tbl['net'].median():+.2f}")
    print(f"  net + koszty == gross co do centa: "
          f"{all(abs(r['net'] + r['koszty'] - r['gross']) < 0.01 for r in rows)}")


if __name__ == "__main__":
    validate(*sys.argv[1:])
