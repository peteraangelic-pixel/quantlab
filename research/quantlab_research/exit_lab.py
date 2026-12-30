"""Laboratorium WYJSC na PRAWDZIWYCH wejsciach Smart_Trade.

Bierzemy jego wejscia (czas, cena, kierunek, wolumen) i podmieniamy tylko
regule wyjscia. Dzieki temu izolujemy wplyw zarzadzania pozycja od przewagi
sygnalu (ktora jest zaszyfrowana i ktorej nie mamy).

Baseline (odtworzenie bota): SL -292.35, TP +292.35, BE trigger +49.7 long /
+39.9 short, po BE trailing w stalym dystansie 34.29.
Walidacja: baseline musi odtwarzac realne wyjscia bota.

Warianty:
  A) BuyBreakeven 200/300/400 vs 497 (szybsza ochrona zysku)
  B) zamkniecie czesciowe: polowa przy +X/oz, reszta normalnie
  C) ciasniejszy trailing po duzym ruchu

Wektoryzowane: peak = cummax, SL po BE = cummax(peak - trail), wiec wyjscie
to pierwszy indeks gdzie cena przebija SL. Bez petli po tikach.
"""
import sys, os
import numpy as np, pandas as pd
from quantlab_research.cbot_replay import parse_events, load_ticks

PQ = sys.argv[1]
SL_ABS, TP_ABS = 292.35, 292.35
BE_L, BE_S, TRAIL = 49.7, 39.9, 34.29
COMM = 0.035
MAX_DAYS = 60

CASES = [("2025 (OOS)", "C:/Users/Vizua/quantlab/cboty/Tests/Test6 sty-gry25/events.json",
          [f"2025-{m:02d}" for m in range(1, 13)]),
         ("2026", "C:/Users/Vizua/quantlab/cboty/Tests/Test4 sty-gru26/events.json",
          [f"2026-{m:02d}" for m in range(1, 8)])]


def sim_one(side, entry, i0, i1, bid, ask, be_trig, trail_d,
            tighten_after=None, trail_tight=None, tp_abs=TP_ABS):
    """Zwraca (exit_price, exit_idx, reason). Wektoryzowane."""
    fav = bid[i0:i1] if side > 0 else ask[i0:i1]      # cena marku/wyjscia
    if len(fav) == 0:
        return entry, i0, "brak"
    if side > 0:
        peak = np.maximum.accumulate(fav)
        prof_peak = peak - entry
    else:
        peak = np.minimum.accumulate(fav)
        prof_peak = entry - peak
    # dystans trailingu (moze sie zacieśniac po duzym ruchu)
    if tighten_after is not None:
        td = np.where(prof_peak >= tighten_after, trail_tight, trail_d)
    else:
        td = np.full(len(fav), trail_d)
    be_on = prof_peak >= be_trig
    sl_trail = peak - side * td
    # SL: przed BE stale entry -+ SL_ABS; po BE monotoniczny trailing
    base = entry - side * SL_ABS
    if side > 0:
        cand = np.where(be_on, sl_trail, -np.inf)
        sl = np.maximum(np.maximum.accumulate(cand), base)
        hit_sl = fav <= sl
        hit_tp = fav >= entry + tp_abs if tp_abs else np.zeros(len(fav), bool)
    else:
        cand = np.where(be_on, sl_trail, np.inf)
        sl = np.minimum(np.minimum.accumulate(cand), base)
        hit_sl = fav >= sl
        hit_tp = fav <= entry - tp_abs if tp_abs else np.zeros(len(fav), bool)
    i_sl = int(np.argmax(hit_sl)) if hit_sl.any() else len(fav)
    i_tp = int(np.argmax(hit_tp)) if hit_tp.any() else len(fav)
    if i_sl <= i_tp and i_sl < len(fav):
        return float(sl[i_sl]), i0 + i_sl, "sl/trail"
    if i_tp < len(fav):
        return float(entry + side * tp_abs), i0 + i_tp, "tp"
    return float(fav[-1]), i1 - 1, "koniec"


def run_policy(trs, ts, bid, ask, be_trig_l=BE_L, be_trig_s=BE_S, trail_d=TRAIL,
               tighten_after=None, trail_tight=None, partial_at=None):
    tot = 0.0
    holds = []
    for tr in trs:
        i0 = int(np.searchsorted(ts, tr["t0"], "left"))
        i1 = min(int(np.searchsorted(ts, tr["t0"] + MAX_DAYS * 86400000, "right")), len(ts))
        if i1 <= i0:
            tot += tr["gross"]; continue
        side, oz, entry = tr["side"], tr["oz"], tr["entry"]
        be = be_trig_l if side > 0 else be_trig_s
        pnl = 0.0
        oz_run = oz
        if partial_at is not None:
            fav = bid[i0:i1] if side > 0 else ask[i0:i1]
            reach = (fav - entry) * side >= partial_at
            if reach.any():
                j = int(np.argmax(reach))
                half = oz / 2.0
                pnl += partial_at * half - 2 * COMM * half
                oz_run = oz - half
        px, iex, why = sim_one(side, entry, i0, i1, bid, ask, be, trail_d,
                               tighten_after, trail_tight)
        pnl += (px - entry) * side * oz_run - 2 * COMM * oz_run
        tot += pnl
        holds.append((ts[iex] - tr["t0"]) / 3.6e6)
    return tot, (np.median(holds) if holds else 0.0)


for label, ev, months in CASES:
    trs = parse_events(ev)
    ts, bid, ask = load_ticks(PQ, months)
    actual = sum(t["gross"] for t in trs)
    base, base_h = run_policy(trs, ts, bid, ask)
    print(f"\n{'='*72}\n=== {label}: {len(trs)} wejsc | bot faktycznie {actual:+,.0f} ===")
    print(f"WALIDACJA baseline (odtworzenie reguly bota): {base:+,.0f} "
          f"= {base/actual*100:.1f}% wyniku bota, mediana trzymania {base_h:.1f}h")
    print(f"\n--- A) BuyBreakeven (prog BE dla longa) ---")
    for be in (20.0, 30.0, 40.0, 49.7):
        t, h = run_policy(trs, ts, bid, ask, be_trig_l=be, be_trig_s=be * 39.9 / 49.7)
        print(f"  BE +${be:5.1f}/oz ({be*10:.0f} pips): {t:+12,.0f}  {t/base*100:6.1f}% baseline  hold {h:5.1f}h")
    print(f"--- B) zamkniecie czesciowe (polowa przy +X, reszta normalnie) ---")
    for pa in (20.0, 26.7, 40.0):
        t, h = run_policy(trs, ts, bid, ask, partial_at=pa)
        print(f"  polowa @ +${pa:4.1f}/oz: {t:+12,.0f}  {t/base*100:6.1f}% baseline")
    print(f"--- C) ciasniejszy trailing po duzym ruchu ---")
    for after, tight in ((100.0, 15.0), (100.0, 20.0), (150.0, 15.0), (60.0, 20.0)):
        t, h = run_policy(trs, ts, bid, ask, tighten_after=after, trail_tight=tight)
        print(f"  po +${after:5.1f}/oz trailing -> ${tight:4.1f}: {t:+12,.0f}  {t/base*100:6.1f}% baseline  hold {h:5.1f}h")
