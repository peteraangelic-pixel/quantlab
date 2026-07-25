"""Odtwarzanie REGULY WEJSCIA Smart_Trade z ~570 realnych transakcji.

Zalozenie: regula jest deterministyczna i lokalna (brak AccessRights = brak
sieci; backtesty powtarzalne offline). Szukamy jej przez porownanie cech w
momentach WEJSCIA vs momentach LOSOWYCH.

To NIE jest kopanie za alfa w szumie (co projekt wielokrotnie obalil) - to
uczenie nadzorowane, gdzie WIEMY, ze deterministyczna regula istnieje.
"""
import sys, os, json, glob
import numpy as np, pandas as pd
from quantlab_research.cbot_replay import parse_events

PQ = sys.argv[1]

SOURCES = [
    ("2022/test1", "C:/Users/Vizua/quantlab/cboty/Tests/2022/test1/events.json", 2022),
    ("2022/test4", "C:/Users/Vizua/quantlab/cboty/Tests/2022/test4/events.json", 2022),
    ("Test6_2025", "C:/Users/Vizua/quantlab/cboty/Tests/Test6 sty-gry25/events.json", 2025),
    ("Test1_2025", "C:/Users/Vizua/quantlab/cboty/Tests/Test1 kwi-gru25/events.json", 2025),
    ("Test4_2026", "C:/Users/Vizua/quantlab/cboty/Tests/Test4 sty-gru26/events.json", 2026),
    ("Test2_2026", "C:/Users/Vizua/quantlab/cboty/Tests/Test2 sty-gru26/events.json", 2026),
]


def build_bars(year_months):
    dfs = []
    for mo in year_months:
        f = os.path.join(PQ, f"XAUUSD_ticks_{mo}.parquet")
        if os.path.exists(f):
            dfs.append(pd.read_parquet(f))
    t = pd.concat(dfs).sort_values("timestamp_ms")
    s = pd.Series(t["bid"].to_numpy(),
                  index=pd.to_datetime(t["timestamp_ms"].to_numpy(), unit="ms", utc=True))
    out = {}
    for tf, rule in (("m5", "5min"), ("h1", "1h"), ("h4", "4h"), ("d1", "1D")):
        b = s.resample(rule).agg(["first", "max", "min", "last"])
        b.columns = ["open", "high", "low", "close"]
        out[tf] = b.dropna()
    return out


def atr(b, n=14):
    tr = pd.concat([b["high"] - b["low"],
                    (b["high"] - b["close"].shift()).abs(),
                    (b["low"] - b["close"].shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def feats_at(bars, when, price):
    """Cechy w momencie `when` przy cenie `price`. Tylko dane PRZESZLE."""
    f = {}
    for tf in ("h1", "h4", "d1"):
        b = bars[tf]
        j = b.index.searchsorted(when) - 1          # ostatni ZAMKNIETY bar
        if j < 20:
            return None
        hi, lo = b["high"].iloc[j], b["low"].iloc[j]
        rng = max(hi - lo, 1e-9)
        f[f"pos_{tf}"] = (price - lo) / rng          # 0=dolek, 1=szczyt
        f[f"dlo_{tf}"] = price - lo
        f[f"dhi_{tf}"] = hi - price
        # skrajnosci z ostatnich 5 barow
        hi5, lo5 = b["high"].iloc[j-4:j+1].max(), b["low"].iloc[j-4:j+1].min()
        f[f"pos5_{tf}"] = (price - lo5) / max(hi5 - lo5, 1e-9)
        f[f"ret_{tf}"] = (b["close"].iloc[j] - b["close"].iloc[j-1]) / b["close"].iloc[j-1] * 1e4
        a = atr(b.iloc[max(0, j-60):j+1]).iloc[-1]
        f[f"atr_{tf}"] = a
        f[f"dlo_atr_{tf}"] = (price - lo) / max(a, 1e-9)
        f[f"dhi_atr_{tf}"] = (hi - price) / max(a, 1e-9)
    # sweep: czy w ostatnich 6 barach h1 cena zeszla ponizej dolka poprzednich 12 i wrocila
    b = bars["h1"]; j = b.index.searchsorted(when) - 1
    prev_lo = b["low"].iloc[j-17:j-5].min(); prev_hi = b["high"].iloc[j-17:j-5].max()
    rec_lo = b["low"].iloc[j-5:j+1].min(); rec_hi = b["high"].iloc[j-5:j+1].max()
    f["sweep_low"] = 1.0 if (rec_lo < prev_lo and price > prev_lo) else 0.0
    f["sweep_high"] = 1.0 if (rec_hi > prev_hi and price < prev_hi) else 0.0
    f["hour"] = when.hour
    return f


rows = []
by_year = {}
for name, path, yr in SOURCES:
    trs = parse_events(path)
    by_year.setdefault(yr, []).extend([(t["t0"], t["side"], t["entry"], name) for t in trs])

rng = np.random.default_rng(0)
for yr, entries in sorted(by_year.items()):
    months = [f"{yr}-{m:02d}" for m in range(1, 13)]
    bars = build_bars(months)
    print(f"[{yr}] bary gotowe, wejsc: {len(entries)}", flush=True)
    idx = bars["h1"].index
    lo_t, hi_t = idx[30], idx[-2]
    for t0, side, entry, src in entries:
        when = pd.Timestamp(t0, unit="ms", tz="UTC")
        if not (lo_t < when < hi_t):
            continue
        f = feats_at(bars, when, entry)
        if f:
            f.update(label=1, side=side, year=yr, src=src)
            rows.append(f)
    # negatywy: losowe momenty (10x wiecej)
    cand = idx[(idx > lo_t) & (idx < hi_t)]
    pick = rng.choice(len(cand), size=min(len(entries) * 10, len(cand)), replace=False)
    for k in pick:
        when = cand[k]
        px = bars["h1"]["close"].iloc[bars["h1"].index.searchsorted(when) - 1]
        f = feats_at(bars, when, px)
        if f:
            f.update(label=0, side=0, year=yr, src="rand")
            rows.append(f)

d = pd.DataFrame(rows)
d.to_parquet(os.path.join(os.path.dirname(PQ), "entry_features.parquet"), index=False)
print(f"\nzebrano: {len(d)} wierszy, wejsc {int((d.label==1).sum())}, losowych {int((d.label==0).sum())}")

# separacja cech: wejscia BUY vs losowe, SELL vs losowe
neg = d[d.label == 0]
for sd, nm in ((1, "BUY"), (-1, "SELL")):
    pos = d[(d.label == 1) & (d.side == sd)]
    if len(pos) < 20: continue
    print(f"\n=== {nm} (n={len(pos)}) vs losowe (n={len(neg)}) — najlepiej separujace cechy ===")
    sep = []
    for c in d.columns:
        if c in ("label", "side", "year", "src"): continue
        a, b = pos[c].dropna(), neg[c].dropna()
        if len(a) < 10 or a.std() == 0: continue
        # standaryzowana roznica srednich (Cohen's d)
        sp = np.sqrt((a.var() + b.var()) / 2) or 1e-9
        sep.append((abs(a.mean() - b.mean()) / sp, c, a.median(), b.median()))
    sep.sort(reverse=True)
    for dd, c, am, bm in sep[:10]:
        print(f"   {c:16s} d={dd:5.2f}  mediana wejscie {am:9.3f} vs losowo {bm:9.3f}")
