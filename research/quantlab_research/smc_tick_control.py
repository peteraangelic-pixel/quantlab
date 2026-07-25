"""KANONICZNA kontrola tikowa sygnalu wejscia (2026-07-22, wymiana z Arena.ai).

Regula kanonu (DECISIONS.md): kazdy test sygnalu wejscia MUSI raportowac
NADWYZKE reguly nad losowymi wejsciami z ta sama geometria wyjsc — liczona
NA TIKACH, nie na barach. Powod: ta sama kontrola na barach H1/M15 dawala
geometrii wyjsc solidny dodatni wynik "sama z siebie" (Arena: mediana losowych
~60-70% wyniku reguly), a na tikach losowe wejscia daja tylko lekki plus
(+0.018..+0.028 R/trx). Dobra kontrola policzona na zlych danych prowadzi
do zlego wniosku rownie skutecznie jak brak kontroli.

Testowana regula (SMC premium/discount, progi dobrane na XAUUSD 2025/2026):
  SELL: pozycja ceny w zakresie zamknietego bara 4H > 0.70 ORAZ dzien D-1 spadkowy
  BUY : pozycja < 0.30
  filtr: ATR14(H1) > rolling-mediana(500)
Geometria wyjsc (ATR-skalowana z P_D Smart_Trade; na zlocie ATR~20 =>
SL 292.35 / BE 49.7 / trailing 34.29):
  SL = 14.6*ATR, BE-trigger = 2.49*ATR (long) / 2.00*ATR (short),
  trailing = 1.71*ATR uruchamiany dopiero po progu BE, TP = SL po drugiej stronie.

Kontrola: N seedow losowych wejsc — ta sama liczba transakcji, ta sama
proporcja long/short, losowanie z TEGO SAMEGO zbioru kandydatow (po filtrze
ATR), identyczna geometria i koszty. Raportujemy nadwyzke i czy regula bije
WSZYSTKIE seedy (przy N=10 sd seedow jest szacowane zgrubnie — nie
przeceniac "sigm"; kryterium podstawowe: regula > max losowych).

Znane uproszczenie: zajetosc slotu pozycji (MAXPOS) przyblizana stalym
oknem tikow, wspolnie dla reguly i kontroli — porownanie fair, sumy R
przyblizone.

⚠️ SPROSTOWANIE 2026-07-22 (wieczor): pierwsza wersja tego modulu (i
nocnych skryptow smc_*) miala DWA look-aheady w referencjach sygnalu:
(1) pos4 liczony wzgledem FORMUJACEGO SIE bara 4H — jego high/low zawiera
przyszlosc ("kupuj blisko tego, co dopiero bedzie dolkiem"); (2) "dzien
spadkowy" z zamkniecia BIEZACEGO dnia (znanego wieczorem). Zlapane testem
parzystosci z cBotem QuantlabSmcPremiumDiscount (cTrader, bary zamkniete:
266 trx vs 603 w silniku na zlocie, shorty 23 vs 146). Skazone i WYCOFANE
wyniki sprzed poprawki: US500 +25.7R/nadwyzka +23.2R, XAUUSD
+57.3R/+46.4R, crash-shorty wr 100%, mapa odpornosci 5 lat, holdout
2023/24, sizing DD. Wiazace sa wylacznie wyniki po poprawce (referencje
po czasie ZAMKNIECIA bara — patrz collect()).

CLI:
    python -m quantlab_research.smc_tick_control <kat_parquet> <SYMBOL> \
        [nseed=10] [mfrom=0000-00] [mto=9999-99]
"""

from __future__ import annotations

import glob
import os
import sys

import numpy as np
import pandas as pd

SL_ATR, BE_ATR, TRAIL_ATR = 14.6, 2.49, 1.71
BE_S_ATR = BE_ATR * 39.9 / 49.7
PREM, DISC, ATRM = 0.70, 0.30, 1.0
MAXPOS = 2
COST_PCT = 0.0002          # koszt round-trip jako ulamek ceny
BUSY_TICKS = 200_000       # przyblizenie zajetosci slotu (wspolne dla obu ramion)


def load(pq_dir: str, sym: str, mfrom: str, mto: str):
    fs = sorted(glob.glob(os.path.join(pq_dir, f"{sym}_ticks_*.parquet")))
    fs = [f for f in fs
          if mfrom <= os.path.basename(f).replace(f"{sym}_ticks_", "").replace(".parquet", "") <= mto]
    if not fs:
        return None
    # pliki miesieczne sa chronologiczne i wewnetrznie posortowane — laczymy
    # numpy bez sort_values (163M wierszy zlota nie miesci sie w pamieci)
    T, B, A = [], [], []
    for f in fs:
        d = pd.read_parquet(f)
        T.append(d["timestamp_ms"].to_numpy())
        B.append(d["bid"].to_numpy())
        A.append(d["ask"].to_numpy())
        del d
    return np.concatenate(T), np.concatenate(B), np.concatenate(A)


def bars(ts, bid, rule):
    s = pd.Series(bid, index=pd.to_datetime(ts, unit="ms", utc=True))
    b = s.resample(rule).agg(["first", "max", "min", "last"])
    b.columns = ["open", "high", "low", "close"]
    return b.dropna()


def atr(b, n=14):
    tr = pd.concat([b["high"] - b["low"], (b["high"] - b["close"].shift()).abs(),
                    (b["low"] - b["close"].shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def sim_R(side, entry, av, i0, i1, bid, ask):
    """R (jednostki ryzyka) jednej pozycji; fille tickowe, trailing po BE."""
    sl_d = SL_ATR * av
    be_t = (BE_ATR if side > 0 else BE_S_ATR) * av
    trail = TRAIL_ATR * av
    fav = bid[i0:i1] if side > 0 else ask[i0:i1]
    if len(fav) == 0:
        return None
    if side > 0:
        peak = np.maximum.accumulate(fav)
        cand = np.where((peak - entry) >= be_t, peak - trail, -np.inf)
        sl = np.maximum(np.maximum.accumulate(cand), entry - sl_d)
        hs, ht = fav <= sl, fav >= entry + sl_d
    else:
        peak = np.minimum.accumulate(fav)
        cand = np.where((entry - peak) >= be_t, peak + trail, np.inf)
        sl = np.minimum(np.minimum.accumulate(cand), entry + sl_d)
        hs, ht = fav >= sl, fav <= entry - sl_d
    i_s = int(np.argmax(hs)) if hs.any() else len(fav)
    i_t = int(np.argmax(ht)) if ht.any() else len(fav)
    if i_s <= i_t and i_s < len(fav):
        px = float(sl[i_s])
    elif i_t < len(fav):
        px = float(entry + side * sl_d)
    else:
        px = float(fav[-1])
    return (px - entry) * side / sl_d - COST_PCT * entry / sl_d


def collect(ts, bid, ask, h1, h4, d1, a1, a1_med, d1_ret, mode,
            rng=None, n_target=None, frac_long=None):
    """mode='rule' | 'random'. Zwraca liste (R, side)."""
    h1c = h1.index
    cand_k = []
    for k in range(30, len(h1c) - 1):
        av = a1.iloc[k]
        amed = a1_med.iloc[k]
        if not np.isfinite(av) or not np.isfinite(amed) or av <= 0 or av < ATRM * amed:
            continue
        cand_k.append(k)
    # WAZNE (poprawka 2026-07-22, zlapana testem parzystosci z cBotem):
    # searchsorted(now)-1 na indeksie barow (lewa krawedz = otwarcie) wskazuje
    # bar FORMUJACY sie — jego high/low/close zawiera PRZYSZLOSC (ten sam
    # look-ahead co pierwotny bug breakout_lab). Referencje musza byc po
    # czasie ZAMKNIECIA: ostatni bar, ktorego close <= now.
    h4_close = (h4.index + pd.Timedelta("4h")).values
    d1_close = (d1.index + pd.Timedelta("1D")).values
    if mode == "rule":
        chosen = []
        for k in cand_k:
            now = h1c[k] + pd.Timedelta("1h")
            j4 = int(np.searchsorted(h4_close, now.to_datetime64(), side="right")) - 1
            jd = int(np.searchsorted(d1_close, now.to_datetime64(), side="right")) - 1
            if j4 < 1 or jd < 1:
                continue
            i_now = int(np.searchsorted(ts, int(now.value // 10 ** 6), "left"))
            if i_now >= len(ts) - 10:
                break
            rngv = max(h4["high"].iloc[j4] - h4["low"].iloc[j4], 1e-12)
            pos4 = (bid[i_now] - h4["low"].iloc[j4]) / rngv
            dr = d1_ret.iloc[jd]      # zwrot ostatniego ZAMKNIETEGO dnia
            if pos4 > PREM and dr < 0:
                chosen.append((k, -1))
            elif pos4 < DISC:
                chosen.append((k, +1))
    else:
        pick = rng.choice(len(cand_k), size=min(n_target, len(cand_k)), replace=False)
        chosen = [(cand_k[p], 1 if rng.random() < frac_long else -1)
                  for p in sorted(pick)]
    out = []
    busy_until: list[int] = []
    for k, side in chosen:
        now = h1c[k] + pd.Timedelta("1h")
        i_now = int(np.searchsorted(ts, int(now.value // 10 ** 6), "left"))
        if i_now >= len(ts) - 10:
            continue
        busy_until = [b for b in busy_until if b > i_now]
        if len(busy_until) >= MAXPOS:
            continue
        av = a1.iloc[k]
        entry = ask[i_now] if side > 0 else bid[i_now]
        r = sim_R(side, entry, av, i_now, min(i_now + 40_000_000, len(ts)), bid, ask)
        if r is None:
            continue
        out.append((r, side))
        busy_until.append(i_now + BUSY_TICKS)
    return out


def main():
    pq_dir, sym = sys.argv[1], sys.argv[2]
    nseed = int(sys.argv[3]) if len(sys.argv) > 3 else 10
    mfrom = sys.argv[4] if len(sys.argv) > 4 else "0000-00"
    mto = sys.argv[5] if len(sys.argv) > 5 else "9999-99"
    d = load(pq_dir, sym, mfrom, mto)
    if d is None:
        print(f"{sym}: brak danych w {pq_dir}")
        return
    ts, bid, ask = d
    print(f"{sym}: {len(ts):,} tikow, "
          f"{pd.to_datetime(ts[0], unit='ms')} .. {pd.to_datetime(ts[-1], unit='ms')}",
          flush=True)
    h1 = bars(ts, bid, "1h")
    h4 = bars(ts, bid, "4h")
    d1 = bars(ts, bid, "1D")
    a1 = atr(h1)
    a1_med = a1.rolling(500, min_periods=100).median()
    d1_ret = d1["close"].pct_change()

    res = collect(ts, bid, ask, h1, h4, d1, a1, a1_med, d1_ret, "rule")
    R = np.array([r for r, s in res])
    sides = np.array([s for r, s in res])
    if not len(R):
        print("regula: 0 transakcji")
        return
    L, S = R[sides > 0], R[sides < 0]
    frac_long = float((sides > 0).mean())
    print(f"REGULA: trx={len(R)} wr={(R > 0).mean():.1%} sumaR={R.sum():+.1f} "
          f"R/trx={R.mean():+.4f}")
    print(f"  LONG : n={len(L):3d} sumaR={L.sum():+7.1f} "
          f"R/trx={L.mean() if len(L) else 0:+.4f}")
    print(f"  SHORT: n={len(S):3d} sumaR={S.sum():+7.1f} "
          f"R/trx={S.mean() if len(S) else 0:+.4f}", flush=True)

    sums = []
    for s in range(nseed):
        rng = np.random.default_rng(1000 + s)
        rr = collect(ts, bid, ask, h1, h4, d1, a1, a1_med, d1_ret, "random",
                     rng=rng, n_target=len(R), frac_long=frac_long)
        arr = np.array([x for x, _ in rr])
        sums.append(arr.sum())
        print(f"  losowe seed{s}: trx={len(arr)} sumaR={arr.sum():+.1f}", flush=True)
    if sums:
        rs = np.array(sums)
        print(f"\n=== {sym} ROZSTRZYGNIECIE ===")
        print(f"regula   : {R.sum():+.1f} R")
        print(f"losowe   : mediana {np.median(rs):+.1f}  min {rs.min():+.1f}  "
              f"max {rs.max():+.1f}")
        print(f"NADWYZKA : {R.sum() - np.median(rs):+.1f} R")
        print(f"regula > max losowych? {'TAK' if R.sum() > rs.max() else 'NIE'}")


if __name__ == "__main__":
    main()
