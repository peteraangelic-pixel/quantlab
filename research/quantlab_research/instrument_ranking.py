"""Ranking instrumentów: zmienność / koszt round-trip (Etap 2, DECISIONS.md
→ „Wybór instrumentu").

Decyzję o instrumencie podejmuje tabela z liczbami, nie przekonanie:

- ZMIENNOŚĆ: annualizowana σ log-zwrotów H1 z długiej historii Dukascopy
  (multi_history + złoto z history.py). Historia bid nie zna spreadu,
  więc…
- KOSZT RT: wyłącznie z WŁASNYCH nagrań recordera — mediana spreadu
  (pełny spread = koszt round-trip: kupno po ask, sprzedaż po bid)
  + prowizja RT wg SPECS, oba w jednostkach zwrotu (podzielone przez mid).
- SCORE = dzienna σ / koszt RT — „ile dziennej zmienności kupujesz za
  jeden pełny koszt wejścia-wyjścia". Bez sensu handlować tam, gdzie
  koszt zjada sigmę.

Flagi jakości zamiast cichego fałszu: EURUSD (spread demo ~0 → koszt
nieprawdziwy) i symbole bez danych dostają score=null z powodem.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import polars as pl

from quantlab_research.backtest import SPECS

#: Symbole, których koszt z tego feedu jest niewiarygodny (ops/README §4).
COST_UNRELIABLE: dict[str, str] = {
    "EURUSD": "spread ~0 na demo (syntetyczny pricing) — koszt zaniżony",
}
MIN_TICKS = 1000  # poniżej tego progu koszt to anegdota, nie pomiar


def rt_cost_from_ticks(ticks: pl.DataFrame) -> pl.DataFrame:
    """Per symbol: mediana mid/spreadu i koszt RT w jednostkach zwrotu.
    commission_ret_rt = 2×prowizja/lot / (contract_size×mid); symbole spoza
    SPECS dostają null (nie zgadujemy cennika)."""
    base = (
        ticks.filter(pl.col("bid").is_not_null() & pl.col("ask").is_not_null())
        .with_columns(
            mid=(pl.col("bid") + pl.col("ask")) / 2,
            spread=pl.col("ask") - pl.col("bid"),
        )
        .group_by("symbol")
        .agg(
            n_ticks=pl.len(),
            mid_med=pl.col("mid").median(),
            spread_med=pl.col("spread").median(),
            zero_spread_share=(pl.col("spread") <= 0).mean(),
        )
        .sort("symbol")
    )
    rows = []
    for r in base.iter_rows(named=True):
        spec = SPECS.get(r["symbol"])
        comm = (
            2 * spec.commission_per_lot_side / (spec.contract_size * r["mid_med"])
            if spec
            else None
        )
        spread_ret = r["spread_med"] / r["mid_med"]
        rows.append(
            {
                **r,
                "spread_ret_rt": spread_ret,
                "commission_ret_rt": comm,
                "cost_rt_ret": (spread_ret + comm) if comm is not None else None,
            }
        )
    return pl.DataFrame(rows)


def annual_vol_table() -> pl.DataFrame:
    """Zmienność annualizowana per symbol z długiej historii H1:
    multi_history (6 symboli) + XAUUSD z mostu gold (OOS 2022+, pełne
    pokrycie). Ta sama formuła co multi_history.summary()."""
    from quantlab_research.history import load_gold_history
    from quantlab_research.multi_history import summary

    vol = summary().select("symbol", "ann_vol_pct")
    gold = load_gold_history()["oos"]
    logret = gold.select(r=(pl.col("close") / pl.col("close").shift(1)).log()).drop_nulls()["r"]
    gold_vol = float(logret.std() or 0.0) * math.sqrt(24 * 252) * 100
    return pl.concat(
        [vol, pl.DataFrame({"symbol": ["XAUUSD"], "ann_vol_pct": [round(gold_vol, 1)]})]
    ).sort("symbol")


def ranking(costs: pl.DataFrame, vols: pl.DataFrame) -> pl.DataFrame:
    """Łączy koszt (nagrania) ze zmiennością (historia) i liczy score =
    dzienna σ / koszt RT. Flagi jakości unieważniają score, nie ukrywają go."""
    df = costs.join(vols, on="symbol", how="full", coalesce=True)
    rows = []
    for r in df.iter_rows(named=True):
        sym = r["symbol"]
        uwaga = None
        score = None
        daily_vol_ret = (r["ann_vol_pct"] / 100.0) / math.sqrt(252) if r["ann_vol_pct"] else None
        if sym in COST_UNRELIABLE:
            uwaga = COST_UNRELIABLE[sym]
        elif r["n_ticks"] is None or r["n_ticks"] < MIN_TICKS:
            uwaga = f"za mało ticków ({r['n_ticks']}) na wiarygodny koszt"
        elif r["cost_rt_ret"] is None:
            uwaga = "brak specyfikacji prowizji (SPECS)"
        elif daily_vol_ret is None:
            uwaga = "brak długiej historii do zmienności"
        else:
            score = daily_vol_ret / r["cost_rt_ret"]
        rows.append(
            {
                "symbol": sym,
                "ann_vol_pct": r["ann_vol_pct"],
                "cost_rt_ret": r["cost_rt_ret"],
                "score_dvol_per_cost": round(score, 1) if score is not None else None,
                "n_ticks": r["n_ticks"],
                "uwaga": uwaga,
            }
        )
    return (
        pl.DataFrame(rows)
        .sort("score_dvol_per_cost", descending=True, nulls_last=True)
    )


def main(argv: list[str] | None = None) -> int:
    """CLI: `python -m quantlab_research.instrument_ranking <katalog ticków>`."""
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print("użycie: python -m quantlab_research.instrument_ranking <katalog ticków>")
        return 2
    files = sorted(Path(args[0]).glob("*.parquet"))
    if not files:
        print(f"brak plików parquet w {args[0]}")
        return 2
    ticks = pl.concat([pl.read_parquet(f) for f in files], how="vertical_relaxed")
    table = ranking(rt_cost_from_ticks(ticks), annual_vol_table())

    print("=== RANKING INSTRUMENTÓW: dzienna σ / koszt RT (nagrania własne) ===")
    with pl.Config(tbl_rows=-1, float_precision=6, fmt_str_lengths=60):
        print(table)
    print("\n--- linia do research/experiments.jsonl ---")
    print(json.dumps({"kind": "instrument_ranking", "results": table.to_dicts()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
