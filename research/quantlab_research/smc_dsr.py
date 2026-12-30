"""DSR reguly SMC premium/discount z LICZNIKIEM PROB (ostatni brakujacy punkt).

Kontekst: `smc_tick_control.py` pokazal, ze regula bije 10 losowych seedow na
3 instrumentach. To NIE wystarcza — projekt ma wlasny werdykt (DECISIONS.md
-> "Ranking areny / best-of-N"), ze najlepszy wynik z rodziny N wariantow jest
zawyzony przez sama statystyke ekstremow. Progi 0.70/0.30/1.0 nie spadly
z nieba: byly wybrane przegladem rodziny. Trzeba wiec policzyc, ile z tego
wyniku wyjasnia liczba prob.

Metoda (Bailey & Lopez de Prado, `deflated_sharpe.py`):
  1. przechodzimy CALA rodzine wariantow (siatka PREM x DISC x ATRM),
  2. dla kazdego liczymy Sharpe PER TRANSAKCJE z serii R (jednostki ryzyka),
  3. SR* = oczekiwane maksimum z N prob przy wariancji Sharpe'ow rodziny,
  4. DSR najlepszego wariantu = P(prawdziwy Sharpe > SR*).

Kryterium (jak w kanonie B3): DSR >= 0.95 = przewaga certyfikowana;
DSR < 0.5 = wynik nieodrozninalny od ekstremum rodziny.

Wydajnosc: `sim_R_chunked` liczy to samo co `smc_tick_control.sim_R`, ale
przetwarza tiki porcjami z wczesnym wyjsciem — oryginal skanowal do konca
zbioru dla KAZDEJ transakcji (40 mln tikow), co przy 27 wariantach byloby
godzinami. Parytet pilnuje test `test_smc_dsr.py`.

CLI:
    python -m quantlab_research.smc_dsr <kat_parquet> <SYMBOL> \
        [--from 2024-01] [--to 2026-07] [--out raport.json]
"""

from __future__ import annotations

import argparse
import json
import os

import numpy as np
import pandas as pd

from quantlab_research.deflated_sharpe import (
    deflated_sharpe_ratio,
    expected_max_sharpe,
    sharpe_ratio,
)
from quantlab_research.smc_tick_control import (
    BE_ATR,
    BE_S_ATR,
    BUSY_TICKS,
    COST_PCT,
    MAXPOS,
    SL_ATR,
    TRAIL_ATR,
    atr,
    bars,
    load,
)

#: Rodzina wariantow reguly — KAZDY policzony wariant liczy sie do n_trials.
#: Progi uzyte w smc_tick_control (0.70/0.30/1.0) sa jednym z jej elementow.
GRID_PREM = (0.65, 0.70, 0.75)
GRID_DISC = (0.25, 0.30, 0.35)
GRID_ATRM = (0.8, 1.0, 1.2)

#: Porcja tikow przetwarzana naraz przy symulacji wyjscia.
CHUNK = 250_000


def sim_R_chunked(side, entry, av, i0, i1, bid, ask, chunk: int = CHUNK):
    """R jednej pozycji — identycznie jak smc_tick_control.sim_R, ale porcjami.

    Stan przenoszony miedzy porcjami: biegnace ekstremum ceny korzystnej
    (`peak`) i biegnace maksimum kandydata na trailing (`cand_acc`). Bez tego
    trailing "zapominalby" szczyt z poprzedniej porcji.
    """
    sl_d = SL_ATR * av
    be_t = (BE_ATR if side > 0 else BE_S_ATR) * av
    trail = TRAIL_ATR * av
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
            cand = np.where((peak - entry) >= be_t, peak - trail, -np.inf)
            cand_acc = np.maximum(np.maximum.accumulate(cand), cand_prev)
            sl = np.maximum(cand_acc, entry - sl_d)
            hs, ht = fav <= sl, fav >= entry + sl_d
        else:
            peak = np.minimum(np.minimum.accumulate(fav), peak_prev)
            cand = np.where((entry - peak) >= be_t, peak + trail, np.inf)
            cand_acc = np.minimum(np.minimum.accumulate(cand), cand_prev)
            sl = np.minimum(cand_acc, entry + sl_d)
            hs, ht = fav >= sl, fav <= entry - sl_d
        i_s = int(np.argmax(hs)) if hs.any() else len(fav)
        i_t = int(np.argmax(ht)) if ht.any() else len(fav)
        if i_s <= i_t and i_s < len(fav):
            return _r(float(sl[i_s]), entry, side, sl_d)
        if i_t < len(fav):
            return _r(float(entry + side * sl_d), entry, side, sl_d)
        peak_prev = peak[-1]
        cand_prev = cand_acc[-1]
        last_px = float(fav[-1])
        pos = end
    if last_px is None:
        return None
    return _r(last_px, entry, side, sl_d)  # pozycja otwarta do konca danych


def _r(px: float, entry: float, side: int, sl_d: float) -> float:
    return (px - entry) * side / sl_d - COST_PCT * entry / sl_d


def collect_rule(ts, bid, ask, h1, h4, d1, a1, a1_med, d1_ret, prem, disc, atrm):
    """Transakcje reguly dla zadanych progow. Referencje po czasie ZAMKNIECIA."""
    h1c = h1.index
    h4_close = (h4.index + pd.Timedelta("4h")).values
    d1_close = (d1.index + pd.Timedelta("1D")).values
    chosen = []
    for k in range(30, len(h1c) - 1):
        av, amed = a1.iloc[k], a1_med.iloc[k]
        if not np.isfinite(av) or not np.isfinite(amed) or av <= 0 or av < atrm * amed:
            continue
        now = h1c[k] + pd.Timedelta("1h")
        j4 = int(np.searchsorted(h4_close, now.to_datetime64(), side="right")) - 1
        jd = int(np.searchsorted(d1_close, now.to_datetime64(), side="right")) - 1
        if j4 < 1 or jd < 1:
            continue
        i_now = int(np.searchsorted(ts, int(now.value // 10**6), "left"))
        if i_now >= len(ts) - 10:
            break
        rngv = max(h4["high"].iloc[j4] - h4["low"].iloc[j4], 1e-12)
        pos4 = (bid[i_now] - h4["low"].iloc[j4]) / rngv
        if pos4 > prem and d1_ret.iloc[jd] < 0:
            chosen.append((k, -1, i_now))
        elif pos4 < disc:
            chosen.append((k, +1, i_now))

    out = []
    busy: list[int] = []
    for k, side, i_now in chosen:
        busy = [b for b in busy if b > i_now]
        if len(busy) >= MAXPOS:
            continue
        av = a1.iloc[k]
        entry = ask[i_now] if side > 0 else bid[i_now]
        r = sim_R_chunked(side, entry, av, i_now, len(ts), bid, ask)
        if r is None:
            continue
        out.append((r, side))
        busy.append(i_now + BUSY_TICKS)
    return out


def run_family(pq_dir: str, sym: str, mfrom: str, mto: str) -> dict:
    """Przechodzi cala rodzine wariantow i liczy DSR najlepszego."""
    d = load(pq_dir, sym, mfrom, mto)
    if d is None:
        return {"error": f"brak danych {sym} w {pq_dir}"}
    ts, bid, ask = d
    h1, h4, d1 = bars(ts, bid, "1h"), bars(ts, bid, "4h"), bars(ts, bid, "1D")
    a1 = atr(h1)
    a1_med = a1.rolling(500, min_periods=50).median()
    d1_ret = d1["close"].pct_change()
    print(f"{sym}: {len(ts):,} tikow, {len(h1)} barow H1", flush=True)

    variants = []
    for prem in GRID_PREM:
        for disc in GRID_DISC:
            for atrm in GRID_ATRM:
                trades = collect_rule(ts, bid, ask, h1, h4, d1, a1, a1_med, d1_ret,
                                      prem, disc, atrm)
                r = np.array([t[0] for t in trades], dtype=float)
                sr = sharpe_ratio(r) if len(r) > 2 else 0.0
                variants.append({
                    "prem": prem, "disc": disc, "atrm": atrm,
                    "n_trx": len(r), "suma_R": float(r.sum()) if len(r) else 0.0,
                    "wr": float((r > 0).mean()) if len(r) else 0.0,
                    "sharpe_per_trx": float(sr),
                    "_r": r,
                })
                print(f"  prem={prem} disc={disc} atrm={atrm}: "
                      f"trx={len(r):4d} sumaR={r.sum():+7.1f} SR={sr:+.3f}", flush=True)

    srs = np.array([v["sharpe_per_trx"] for v in variants])
    best = max(variants, key=lambda v: v["sharpe_per_trx"])
    n_trials = len(variants)
    var_trials = float(np.var(srs, ddof=1))
    sr_star = expected_max_sharpe(n_trials, var_trials)
    dsr = deflated_sharpe_ratio(best["_r"], n_trials, var_trials)

    # wariant "kanoniczny" (progi z smc_tick_control) — do porownania
    canon = next(v for v in variants
                 if (v["prem"], v["disc"], v["atrm"]) == (0.70, 0.30, 1.0))
    dsr_canon = deflated_sharpe_ratio(canon["_r"], n_trials, var_trials)

    return {
        "symbol": sym, "okres": [mfrom, mto],
        "n_trials": n_trials,
        "wariancja_sharpe_rodziny": var_trials,
        "SR_star_prog": float(sr_star),
        "najlepszy": {k: v for k, v in best.items() if k != "_r"},
        "DSR_najlepszego": float(dsr),
        "kanoniczny_0.70_0.30_1.0": {k: v for k, v in canon.items() if k != "_r"},
        "DSR_kanonicznego": float(dsr_canon),
        "rodzina": [{k: v for k, v in x.items() if k != "_r"} for x in variants],
        "werdykt": (
            "PRZEWAGA CERTYFIKOWANA" if dsr >= 0.95
            else "NIEROZSTRZYGNIETE" if dsr >= 0.5
            else "NIEODROZNIALNE od ekstremum rodziny"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pq_dir")
    ap.add_argument("symbol")
    ap.add_argument("--from", dest="mfrom", default="0000-00")
    ap.add_argument("--to", dest="mto", default="9999-99")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)

    res = run_family(a.pq_dir, a.symbol, a.mfrom, a.mto)
    if "error" in res:
        print(res["error"])
        return 1
    print("\n=== DSR z licznikiem prob ===")
    print(f"prob w rodzinie      : {res['n_trials']}")
    print(f"wariancja Sharpe'ow  : {res['wariancja_sharpe_rodziny']:.5f}")
    print(f"SR* (prog ekstremum) : {res['SR_star_prog']:+.4f}")
    b = res["najlepszy"]
    print(f"najlepszy wariant    : prem={b['prem']} disc={b['disc']} atrm={b['atrm']} "
          f"trx={b['n_trx']} sumaR={b['suma_R']:+.1f} SR={b['sharpe_per_trx']:+.4f}")
    print(f"DSR najlepszego      : {res['DSR_najlepszego']:.4f}")
    print(f"DSR kanonicznego     : {res['DSR_kanonicznego']:.4f}")
    print(f"WERDYKT              : {res['werdykt']}")
    if a.out:
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2, ensure_ascii=False)
        print(f"raport -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
