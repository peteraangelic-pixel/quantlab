"""Test hipotezy uzytkownika: zamykac przy +X/oz i NATYCHMIAST wchodzic ponownie
po tej samej cenie -> czy tygodniowy/roczny wynik bedzie podobny?

Symulacja w oknie KAZDEJ realnej transakcji bota (od jej wejscia do jej wyjscia),
na tych samych tikach, ze wszystkimi kosztami:
- wyjscie po BID (long) / ASK (short), ponowne wejscie po ASK / BID  -> spread placony,
- komisja 0.035 USD/oz od kazdej strony,
- po kazdym ponownym wejsciu stop RESETUJE sie na -292.35 od nowej ceny (jak w bocie),
- jesli stop trafiony -> pozycja zamknieta ze strata i koniec dla tej transakcji.
Wielkosc pozycji stala (izoluje efekt cyklowania od skladania).
"""
import sys, os, numpy as np, pandas as pd
from quantlab_research.cbot_replay import parse_events, load_ticks

PQ = sys.argv[1]
SL_ABS = 292.35
COMM = 0.035

CASES = [("2025 (OOS)", "C:/Users/Vizua/quantlab/cboty/Tests/Test6 sty-gry25/events.json",
          [f"2025-{m:02d}" for m in range(1, 13)]),
         ("2026", "C:/Users/Vizua/quantlab/cboty/Tests/Test4 sty-gru26/events.json",
          [f"2026-{m:02d}" for m in range(1, 8)])]


def cycle_trade(side, oz, entry_px, bid, ask, i0, i1, target_oz):
    """Zwraca (banked_usd, n_cykli, czy_stop)."""
    banked = 0.0
    cur = entry_px
    cycles = 0
    for i in range(i0, i1):
        fav = bid[i] if side > 0 else ask[i]        # cena wyjscia (mark)
        prof = (fav - cur) * side
        if prof >= target_oz:
            # zamknij po fav, zaplac komisje x2 (zamkniecie + otwarcie), wejdz po drugiej stronie
            banked += prof * oz - 2 * COMM * oz
            cur = ask[i] if side > 0 else bid[i]    # ponowne wejscie placi spread
            cycles += 1
        elif prof <= -SL_ABS:
            banked += -SL_ABS * oz - COMM * oz
            return banked, cycles, True
    fav = bid[i1 - 1] if side > 0 else ask[i1 - 1]
    banked += (fav - cur) * side * oz - COMM * oz
    return banked, cycles, False


for label, ev, months in CASES:
    trs = parse_events(ev)
    ts, bid, ask = load_ticks(PQ, months)
    actual = sum(t["gross"] for t in trs)
    print(f"\n=== {label}: {len(trs)} transakcji, bot faktycznie {actual:+,.0f} ===", flush=True)
    print(f"  prog        wynik cyklowania    % bota    cykli   stopow trafionych")
    for tgt in (13.4, 20.0, 26.7, 40.0):
        tot = 0.0; ncyc = 0; nstop = 0
        for tr in trs:
            i0 = int(np.searchsorted(ts, tr["t0"], "left"))
            i1 = int(np.searchsorted(ts, tr["t1"], "right"))
            if i1 <= i0:
                tot += tr["gross"]; continue
            b, c, s = cycle_trade(tr["side"], tr["oz"], tr["entry"], bid, ask, i0, i1, tgt)
            tot += b; ncyc += c; nstop += int(s)
        pct_margin = 30 * tgt / 4007 * 100
        print(f"  +${tgt:5.1f}/oz (~{pct_margin:4.1f}% marg): {tot:+12,.0f}  {tot/actual*100:6.1f}%   "
              f"{ncyc:6d}   {nstop}/{len(trs)}", flush=True)
