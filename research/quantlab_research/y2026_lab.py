"""Laboratorium 2026: pobic Smart_Trade na JEGO wlasnym reżimie i geometrii.

Decyzja uzytkownika (2026-07-25): oceniamy wylacznie 2026. Uzasadnienie:
skoro reguly wejscia bota NIE udalo sie odgadnac (sufit AUC 0.67,
`smc_reverse.py`), to ocenianie kandydatow po 2022-2025 jest ocenianiem
w cudzym reżimie. Zapisane ryzyko tej decyzji: regula dobrana na 2026 nie
mowi nic o 2027, a okno testowe (V-VII) to ~3 miesiace, wiec slupki bledu
sa szerokie. Dlatego mimo zawezenia do 2026 trzymamy podzial W CZASIE:
uczenie I-IV, ocena V-VII, progi wybierane WYLACZNIE na I-IV.

Zmiana podejscia wzgledem `smc_reverse.py`: nie zgadujemy, gdzie wchodzil
bot (to sie nie udalo), tylko uczymy modelu WPROST tego, co przy JEGO
geometrii wyjsc daje dodatnie R. To konkurencja, nie imitacja — bot jest
jednym ze sposobow wybierania momentow, my szukamy lepszego.

Geometria = doslownie P_D (nie skalowana ATR), zeby R bylo porownywalne
z R bota co do jednostki:
  SL 292.35, TP 292.35, BE long 49.7 / short 39.9, trailing 34.29,
  MaxOpenPositions 2. Koszt round-trip 0.02% ceny.

Benchmark do pobicia (z events.json Test4 = P_D, przeliczone na R):
  caly 2026: 370 trx, +69.0R, wr 99.7%, +0.186 R/trx
  V-VII 2026: 124 trx, +23.7R, wr 100%, +0.191 R/trx

CLI:
    python -m quantlab_research.y2026_lab <kat_parquet> <kat_barow> \
        [--split 2026-05] [--seeds 10] [--out raport.json]
"""

from __future__ import annotations

import argparse
import json
import os

import numpy as np
import pandas as pd

from quantlab_research.smc_reverse import FEATURES, Bars, features_at
from quantlab_research.smc_tick_control import load

# --- geometria P_D, doslownie (jednostki ceny XAUUSD) ---
SL_ABS = 292.35
TP_ABS = 292.35
BE_LONG = 49.7
BE_SHORT = 39.9
TRAIL = 34.29
MAXPOS = 2
COST_PCT = 0.0002
CHUNK = 250_000


#: Backtest bota w tym samym reżimie — benchmark liczony z JEGO events.json,
#: nie wpisywany recznie (P_D = Test4, SL 2923.5 pipsow = 292.35 ceny).
BOT_EVENTS = "C:/Users/Vizua/quantlab/cboty/Tests/Test4 sty-gru26/events.json"


def bot_benchmark(t_from: str, t_to: str, path: str = BOT_EVENTS) -> dict:
    """Wynik P_D w oknie [t_from, t_to) przeliczony na R (R = SL bota)."""
    ev = json.load(open(path, encoding="utf-8"))
    by: dict = {}
    for e in ev:
        by.setdefault(e["positionId"], []).append(e)
    lo = pd.Timestamp(t_from).value // 10**6
    hi = pd.Timestamp(t_to).value // 10**6
    rs = []
    for evs in by.values():
        evs.sort(key=lambda x: x["serial"])
        op = next((x for x in evs if x.get("entryPrice") and "Utw" in x["event"]), None)
        cl = next((x for x in evs if x.get("closePrice") is not None), None)
        if not op or not cl or not (lo <= op["time"] < hi):
            continue
        side = 1 if op["type"] == "Buy" else -1
        rs.append((cl["closePrice"] - op["entryPrice"]) * side / SL_ABS)
    r = np.array(rs, dtype=float)
    if len(r) == 0:
        return {"n": 0, "sumaR": 0.0, "wr": 0.0, "R_na_trx": 0.0}
    return {"n": int(len(r)), "sumaR": float(r.sum()),
            "wr": float((r > 0).mean()), "R_na_trx": float(r.mean())}


def sim_R_pd(side: int, entry: float, i0: int, i1: int, bid, ask, chunk: int = CHUNK):
    """R jednej pozycji przy geometrii P_D. Porcjami, z wczesnym wyjsciem.

    Trailing rusza dopiero po progu BE i idzie w stalym dystansie od szczytu
    (tak dziala TrailingSL=31% w bocie: SL = szczyt -/+ BE*(1-0.31)).
    """
    be_t = BE_LONG if side > 0 else BE_SHORT
    src = bid if side > 0 else ask
    if i1 <= i0:
        return None
    peak_prev = -np.inf if side > 0 else np.inf
    cand_prev = -np.inf if side > 0 else np.inf
    last_px = None
    pos = i0
    while pos < i1:
        end = min(pos + chunk, i1)
        fav = src[pos:end]
        if len(fav) == 0:
            break
        if side > 0:
            peak = np.maximum(np.maximum.accumulate(fav), peak_prev)
            cand = np.where((peak - entry) >= be_t, peak - TRAIL, -np.inf)
            cand_acc = np.maximum(np.maximum.accumulate(cand), cand_prev)
            sl = np.maximum(cand_acc, entry - SL_ABS)
            hs, ht = fav <= sl, fav >= entry + TP_ABS
        else:
            peak = np.minimum(np.minimum.accumulate(fav), peak_prev)
            cand = np.where((entry - peak) >= be_t, peak + TRAIL, np.inf)
            cand_acc = np.minimum(np.minimum.accumulate(cand), cand_prev)
            sl = np.minimum(cand_acc, entry + SL_ABS)
            hs, ht = fav >= sl, fav <= entry - TP_ABS
        i_s = int(np.argmax(hs)) if hs.any() else len(fav)
        i_t = int(np.argmax(ht)) if ht.any() else len(fav)
        if i_s <= i_t and i_s < len(fav):
            return _r(float(sl[i_s]), entry, side), pos + i_s
        if i_t < len(fav):
            return _r(float(entry + side * TP_ABS), entry, side), pos + i_t
        peak_prev, cand_prev = peak[-1], cand_acc[-1]
        last_px = float(fav[-1])
        pos = end
    if last_px is None:
        return None
    return _r(last_px, entry, side), i1 - 1


def _r(px: float, entry: float, side: int) -> float:
    return (px - entry) * side / SL_ABS - COST_PCT * entry / SL_ABS


def build_candidates(ts, bid, ask, bars: Bars, grid_index) -> pd.DataFrame:
    """Dla KAZDEGO zamkniecia bara siatki: cechy + R obu stron.

    R liczone dla obu kierunkow niezaleznie od tego, czy ktokolwiek by wszedl —
    to jest etykieta "co by dalo wejscie tutaj", czyli material do nauki
    wybierania momentow.
    """
    step = pd.Timedelta(grid_index.freq or (grid_index[1] - grid_index[0]))
    rows, feats, meta = [], [], []
    for k in range(len(grid_index)):
        now = grid_index[k] + step
        t64 = now.to_datetime64()
        i_now = int(np.searchsorted(ts, int(now.value // 10**6), "left"))
        if i_now >= len(ts) - 10:
            break
        f = features_at(bars, t64, float(bid[i_now]))
        if f is None:
            continue
        rl = sim_R_pd(1, float(ask[i_now]), i_now, len(ts), bid, ask)
        rs = sim_R_pd(-1, float(bid[i_now]), i_now, len(ts), bid, ask)
        if rl is None or rs is None:
            continue
        feats.append(f)
        rows.append((rl[0], rs[0], rl[1], rs[1]))
        meta.append((now, i_now))
    df = pd.DataFrame(feats, columns=FEATURES)
    df["R_long"] = [r[0] for r in rows]
    df["R_short"] = [r[1] for r in rows]
    df["out_long"] = [r[2] for r in rows]
    df["out_short"] = [r[3] for r in rows]
    df["t"] = [m[0] for m in meta]
    df["i_tick"] = [m[1] for m in meta]
    return df


def apply_slots(picks: list[tuple[int, int, int, float]]) -> list[tuple[int, int, int, float]]:
    """Filtr zajetosci slotow (MaxOpenPositions=2) po FAKTYCZNYCH czasach wyjscia.

    Wersja z kanonu przyblizala zajetosc stalym oknem 200 tys. tikow (~1 dzien
    zlota), a mediana trzymania P_D to 10 h przy p90 = 66 h — przyblizenie
    zwalnialo slot za wczesnie przy dlugich pozycjach i za pozno przy krotkich.
    Tutaj kazda pozycja zna swoj tik wyjscia z symulacji, wiec liczymy dokladnie.
    """
    out: list[tuple[int, int, int, float]] = []
    busy: list[int] = []
    for i_in, i_out, side, r in sorted(picks):
        busy = [b for b in busy if b > i_in]
        if len(busy) >= MAXPOS:
            continue
        out.append((i_in, i_out, side, r))
        busy.append(i_out)
    return out


def schedule_by_value(picks: list[tuple[int, int, int, float]]) -> list:
    """Harmonogram zachlanny PO WARTOSCI: bierz najlepsze R, jesli slot wolny.

    Wersja chronologiczna (`apply_slots`) zaniza sufit — pierwsza lepsza
    pozycja potrafi zablokowac slot na dni i wyrzucic pozniejsze, lepsze.
    Do liczenia GORNEJ GRANICY (co dalo sie wycisnac z tego okna) trzeba
    kolejnosci wg wartosci.

    Pojemnosc sprawdzana na CALYM przedziale pozycji, nie tylko w chwili
    wejscia: sprawdzanie samego wejscia przepuszczalo harmonogramy z trzema
    pozycjami naraz i zawyzalo sufit (zlapane testem)."""
    taken: list[tuple[int, int]] = []
    out = []
    for i_in, i_out, side, r in sorted(picks, key=lambda x: -x[3]):
        over = [(a, b) for a, b in taken if a < i_out and b > i_in]
        # maksymalna liczba rownoczesnych pozycji w [i_in, i_out) po dodaniu tej
        points = sorted({i_in} | {a for a, _ in over if a >= i_in})
        peak = max((sum(1 for a, b in over if a <= p < b) for p in points), default=0)
        if peak + 1 > MAXPOS:
            continue
        taken.append((i_in, i_out))
        out.append((i_in, i_out, side, r))
    return out


def evaluate_picks(picks) -> dict:
    r = np.array([p[-1] for p in picks], dtype=float)
    if len(r) == 0:
        return {"n": 0, "sumaR": 0.0, "wr": 0.0, "R_na_trx": 0.0}
    return {
        "n": int(len(r)),
        "sumaR": float(r.sum()),
        "wr": float((r > 0).mean()),
        "R_na_trx": float(r.mean()),
    }


def run(pq_dir: str, bars_dir: str, split: str, seeds: int, quantile: float,
        grid: str = "m15") -> dict:
    ts, bid, ask = load(pq_dir, "XAUUSD", "2026-01", "2026-07")
    bars = Bars(bars_dir)
    # Siatka kandydatow: bot wchodzi INTRABAR (arbitralne minuty), wiec siatka
    # H1 dawalaby mu przewage samej czestotliwosci prob. M15 zbliza szanse.
    g = pd.read_parquet(os.path.join(bars_dir, f"XAUUSD_{'m5' if grid == 'm5' else 'h1'}.parquet"))
    idx = pd.DatetimeIndex(g.index)
    if idx.tz is not None:
        idx = idx.tz_convert(None)
    g = g.set_axis(idx)
    g = g[(idx >= pd.Timestamp("2026-01-01")) & (idx < pd.Timestamp("2026-08-01"))]
    if grid == "m15":
        g = g[pd.DatetimeIndex(g.index).minute % 15 == 0]
    print(f"tikow 2026: {len(ts):,}, kandydatow siatki {grid}: {len(g)}", flush=True)

    cache = os.path.join(bars_dir, f"y2026_candidates_{grid}.parquet")
    if os.path.exists(cache):
        df = pd.read_parquet(cache)
        print(f"kandydaci z cache: {cache}", flush=True)
    else:
        df = build_candidates(ts, bid, ask, bars, pd.DatetimeIndex(g.index))
        df.to_parquet(cache)
    cut = pd.Timestamp(split + "-01")
    tr, te = df[df["t"] < cut].copy(), df[df["t"] >= cut].copy()
    print(f"kandydatow: trening {len(tr)}, test {len(te)}", flush=True)

    from sklearn.ensemble import HistGradientBoostingRegressor

    x_tr = tr[FEATURES].to_numpy()
    x_te = te[FEATURES].to_numpy()
    ml = HistGradientBoostingRegressor(max_depth=4, max_iter=250, learning_rate=0.05,
                                       random_state=0).fit(x_tr, tr["R_long"].to_numpy())
    ms = HistGradientBoostingRegressor(max_depth=4, max_iter=250, learning_rate=0.05,
                                       random_state=0).fit(x_tr, tr["R_short"].to_numpy())

    def picks_for(frame, xx, thr):
        pl, ps = ml.predict(xx), ms.predict(xx)
        best_side = np.where(pl >= ps, 1, -1)
        best_pred = np.maximum(pl, ps)
        out = []
        for i in np.where(best_pred >= thr)[0]:
            side = int(best_side[i])
            col_r = "R_long" if side > 0 else "R_short"
            col_o = "out_long" if side > 0 else "out_short"
            out.append((int(frame["i_tick"].iloc[i]), int(frame[col_o].iloc[i]),
                        side, float(frame[col_r].iloc[i])))
        return apply_slots(out)

    # prog WYLACZNIE z treningu: kwantyl przewidywanego R
    pl_tr, ps_tr = ml.predict(x_tr), ms.predict(x_tr)
    thr = float(np.quantile(np.maximum(pl_tr, ps_tr), quantile))

    res_tr = evaluate_picks(picks_for(tr, x_tr, thr))
    picks_te = picks_for(te, x_te, thr)
    res_te = evaluate_picks(picks_te)

    # --- kontrole na tym samym oknie testowym ---
    n_te = res_te["n"]
    frac_long = (np.mean([p[2] > 0 for p in picks_te]) if n_te else 0.5)
    rng = np.random.default_rng(0)
    ctrl = []
    for s in range(seeds):
        r2 = np.random.default_rng(1000 + s)
        idx = r2.choice(len(te), size=min(n_te, len(te)), replace=False)
        out = []
        for i in sorted(idx):
            side = 1 if r2.random() < frac_long else -1
            col_r = "R_long" if side > 0 else "R_short"
            col_o = "out_long" if side > 0 else "out_short"
            out.append((int(te["i_tick"].iloc[i]), int(te[col_o].iloc[i]), side,
                        float(te[col_r].iloc[i])))
        ctrl.append(evaluate_picks(apply_slots(out)))
    del rng

    # zawsze-long na tych samych kandydatach (beta reżimu)
    al = apply_slots([
        (int(te["i_tick"].iloc[i]), int(te["out_long"].iloc[i]), 1,
         float(te["R_long"].iloc[i])) for i in range(len(te))
    ])
    # sufit: wybor najlepszej strony ex post (nieosiagalny, mierzy zapas)
    best_ex_post = apply_slots([
        (int(te["i_tick"].iloc[i]),
         int(te["out_long"].iloc[i] if te["R_long"].iloc[i] >= te["R_short"].iloc[i]
             else te["out_short"].iloc[i]),
         1 if te["R_long"].iloc[i] >= te["R_short"].iloc[i] else -1,
         float(max(te["R_long"].iloc[i], te["R_short"].iloc[i])))
        for i in range(len(te))
    ])

    best_pairs = [
        (int(te["i_tick"].iloc[i]),
         int(te["out_long"].iloc[i] if te["R_long"].iloc[i] >= te["R_short"].iloc[i]
             else te["out_short"].iloc[i]),
         1 if te["R_long"].iloc[i] >= te["R_short"].iloc[i] else -1,
         float(max(te["R_long"].iloc[i], te["R_short"].iloc[i])))
        for i in range(len(te))
    ]
    ceiling_value = schedule_by_value(best_pairs)

    # ile tikow trwa symulowana pozycja (kontrola modelu wyjscia: bot ma
    # mediane 10 h, p90 66 h — jesli nasze pozycje trwaja duzo dluzej,
    # to nie jest ta sama geometria)
    hold = np.array([p[1] - p[0] for p in best_pairs], dtype=float)
    tick_per_h = len(ts) / ((ts[-1] - ts[0]) / 3_600_000.0)
    hold_h = hold / max(tick_per_h, 1e-9)

    bot = bot_benchmark(split + "-01", "2026-08-01")
    bot_tr = bot_benchmark("2026-01-01", split + "-01")

    ctrl_sum = [c["sumaR"] for c in ctrl]
    return {
        "prog_z_treningu": thr,
        "kwantyl": quantile,
        "trening_I_IV": res_tr,
        "test_V_VII": res_te,
        "kontrola_losowa": {
            "mediana_sumaR": float(np.median(ctrl_sum)),
            "max_sumaR": float(np.max(ctrl_sum)),
            "min_sumaR": float(np.min(ctrl_sum)),
            "wszystkie": [round(v, 2) for v in ctrl_sum],
        },
        "zawsze_long": evaluate_picks(al),
        "sufit_ex_post_chronologicznie": evaluate_picks(best_ex_post),
        "sufit_ex_post_po_wartosci": evaluate_picks(ceiling_value),
        "czas_trzymania_h": {
            "mediana": float(np.median(hold_h)),
            "p90": float(np.percentile(hold_h, 90)),
            "bot_P_D": {"mediana": 10.07, "p90": 65.97},
        },
        "bot_P_D_test": bot,
        "bot_P_D_trening": bot_tr,
        "bije_bota": res_te["sumaR"] > bot["sumaR"],
        "bije_kazda_kontrole": res_te["sumaR"] > max(ctrl_sum) if ctrl_sum else False,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pq_dir")
    ap.add_argument("bars_dir")
    ap.add_argument("--split", default="2026-05")
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--quantile", type=float, default=0.90)
    ap.add_argument("--grid", default="m15", choices=("h1", "m15", "m5"))
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)

    res = run(a.pq_dir, a.bars_dir, a.split, a.seeds, a.quantile, a.grid)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if a.out:
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2, ensure_ascii=False)
        print(f"raport -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
