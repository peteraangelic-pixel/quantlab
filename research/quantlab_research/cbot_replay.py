"""Niezalezna weryfikacja backtestow cTrader na WLASNYCH tikach bid+ask.

Po co: raport cTradera to twierdzenie, nie dowod. Ten modul bierze `events.json`
z backtestu i sprawdza na naszych tikach, czy (a) ceny wejscia/wyjscia byly
realnie osiagalne, (b) PnL sie zgadza, (c) jak blisko stopa strategia byla
(MAE), (d) jaka byla ekspozycja kierunkowa (ryzyko skorelowanego stop-outu).

Tym narzedziem zweryfikowano serie Test1-Test6 Smart_Trade_H4 (2026-07-21):
max odchylka cen 0.000 USD/oz we wszystkich 6 => wyniki realne, nie artefakt.
Kontrast: Maya/Inca na barach M1 rozpadly sie w tym samym tescie (gridbots.py).

CLI:
    python -m quantlab_research.cbot_replay <events.json> <kat_parquet> <mies1,mies2,...>
"""

from __future__ import annotations

import json
import os
import sys

import numpy as np
import pandas as pd

COMMISSION_PER_OZ_SIDE = 0.035
LEVERAGE = 30
MIN_FREE_MARGIN = 0.5


def parse_events(path: str) -> list[dict]:
    """events.json cTradera -> lista zamknietych transakcji.

    Zdarzenia: 'Utworz Pozycje' (wejscie), 'Pozycja Zmodyfikowana (S/L)'
    (trailing), 'Osiagnieto Stop Loss' / 'Pozycja Zamknieta' (wyjscie).
    """
    ev = json.load(open(path, encoding="utf-8"))
    pos: dict = {}
    for e in ev:
        pos.setdefault(e["positionId"], []).append(e)
    out = []
    for pid, evs in pos.items():
        evs.sort(key=lambda x: x["serial"])
        op = next((x for x in evs if x.get("entryPrice") and x.get("closePrice") is None
                   and "Utw" in x["event"]), None)
        cl = next((x for x in evs if x.get("closePrice") is not None), None)
        if op is None or cl is None:
            continue
        out.append(dict(pid=pid, t0=op["time"], t1=cl["time"],
                        side=1 if op["type"] == "Buy" else -1, oz=op["volume"],
                        entry=op["entryPrice"], exit=cl["closePrice"],
                        sl0=op.get("sl"), gross=cl["grossProfit"],
                        eq=cl.get("equity"),
                        n_mods=sum(1 for x in evs if "Zmodyfikowana" in x["event"])))
    out.sort(key=lambda x: x["t0"])
    return out


def load_ticks(pq_dir: str, months: list[str]) -> tuple:
    dfs = [pd.read_parquet(os.path.join(pq_dir, f"XAUUSD_ticks_{m}.parquet"))
           for m in months
           if os.path.exists(os.path.join(pq_dir, f"XAUUSD_ticks_{m}.parquet"))]
    if not dfs:
        raise FileNotFoundError(f"brak parquetow dla {months} w {pq_dir}")
    t = pd.concat(dfs).sort_values("timestamp_ms").reset_index(drop=True)
    return (t["timestamp_ms"].to_numpy(), t["bid"].to_numpy(), t["ask"].to_numpy())


def verify(trades: list[dict], ticks: tuple) -> dict:
    """Sprawdza osiagalnosc cen i odtwarza PnL. Zwraca metryki + ramke."""
    ts, bid, ask = ticks
    rows = []
    for tr in trades:
        j0 = max(int(np.searchsorted(ts, tr["t0"], "right")) - 1, 0)
        j1 = max(int(np.searchsorted(ts, tr["t1"], "right")) - 1, 0)
        i0 = int(np.searchsorted(ts, tr["t0"], "left"))
        i1 = int(np.searchsorted(ts, tr["t1"], "right"))
        # long wchodzi po ASK i wychodzi po BID; short odwrotnie
        exp_in = ask[j0] if tr["side"] > 0 else bid[j0]
        exp_out = bid[j1] if tr["side"] > 0 else ask[j1]
        if i1 > i0:
            mae = (tr["entry"] - bid[i0:i1].min()) if tr["side"] > 0 \
                  else (ask[i0:i1].max() - tr["entry"])
        else:
            mae = np.nan
        sl_dist = abs(tr["entry"] - tr["sl0"]) if tr["sl0"] else np.nan
        eq_before = (tr["eq"] - tr["gross"]) if tr["eq"] else np.nan
        rows.append(dict(
            pid=tr["pid"], side=tr["side"], oz=tr["oz"], entry=tr["entry"],
            exit=tr["exit"], gross=tr["gross"],
            pnl_mine=(tr["exit"] - tr["entry"]) * tr["oz"] * tr["side"]
                     - 2 * COMMISSION_PER_OZ_SIDE * tr["oz"],
            d_in=tr["entry"] - exp_in, d_out=tr["exit"] - exp_out,
            mae=mae, sl_dist=sl_dist,
            mae_frac=mae / sl_dist if sl_dist else np.nan,
            mae_pct_eq=mae * tr["oz"] / eq_before * 100 if eq_before and eq_before > 0 else np.nan,
            eq=tr["eq"], t0=tr["t0"], t1=tr["t1"],
            hold_h=(tr["t1"] - tr["t0"]) / 3.6e6))
    df = pd.DataFrame(rows)
    eq = df["eq"].dropna().to_numpy()
    dd = float(((eq - np.maximum.accumulate(eq)) / np.maximum.accumulate(eq) * 100).min()) \
        if len(eq) else float("nan")
    return dict(
        n=len(df),
        n_long=int((df["side"] > 0).sum()), n_short=int((df["side"] < 0).sum()),
        gross_raport=float(df["gross"].sum()),
        pnl_nasz=float(df["pnl_mine"].sum()),
        max_odchylka_ceny=float(pd.concat([df["d_in"].abs(), df["d_out"].abs()]).max()),
        win_rate=float((df["gross"] > 0).mean()),
        najgorsza_trx=float(df["gross"].min()),
        max_dd_pct=dd,
        mae_frac_max=float(df["mae_frac"].max()),
        mae_pct_eq_max=float(df["mae_pct_eq"].max()),
        df=df,
    )


def directional_exposure(trades: list[dict]) -> dict:
    """Ryzyko skorelowanego stop-outu: max suma ryzyka-do-stopa w JEDNYM kierunku."""
    pts = []
    for tr in trades:
        active = [o for o in trades if o["t0"] <= tr["t0"] < o["t1"]]
        eq_now = (tr["eq"] - tr["gross"]) if tr["eq"] else None
        if not eq_now or eq_now <= 0:
            continue
        for sd in (1, -1):
            same = [o for o in active if o["side"] == sd and o["sl0"]]
            if not same:
                continue
            risk = sum(o["oz"] * abs(o["entry"] - o["sl0"]) for o in same)
            pts.append(risk / eq_now * 100)
    if not pts:
        return dict(max_pct=float("nan"), median_pct=float("nan"))
    return dict(max_pct=float(np.max(pts)), median_pct=float(np.median(pts)))


def main():
    events, pq_dir, months = sys.argv[1], sys.argv[2], sys.argv[3].split(",")
    trades = parse_events(events)
    ticks = load_ticks(pq_dir, months)
    r = verify(trades, ticks)
    exp = directional_exposure(trades)
    print(f"transakcji: {r['n']}  (long {r['n_long']} / short {r['n_short']})")
    print(f"gross wg raportu cTrader : {r['gross_raport']:+,.0f}")
    print(f"PnL odtworzony z komisja : {r['pnl_nasz']:+,.0f}")
    print(f"MAX odchylka ceny od naszych tikow: {r['max_odchylka_ceny']:.4f} USD/oz"
          f"   <- 0.000 = ceny realnie osiagalne")
    print(f"win rate {r['win_rate']:.1%} | najgorsza trx {r['najgorsza_trx']:+,.0f} "
          f"| max DD {r['max_dd_pct']:.1f}%")
    print(f"MAE: max {r['mae_frac_max']:.2f} dystansu do stopa (1.00 = trafiony), "
          f"max {r['mae_pct_eq_max']:.1f}% equity")
    print(f"ekspozycja kierunkowa: max {exp['max_pct']:.1f}% equity, "
          f"mediana {exp['median_pct']:.1f}%")


if __name__ == "__main__":
    main()
