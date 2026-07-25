"""HOLDOUT reguly SMC premium/discount: 2022/2023/2024 przy ZAMROZONYCH progach
wybranych na 2025/2026. 2023 i 2024 nietkniete (brak backtestow => zadne wejscie
stamtad nie trafilo do analizy cech ani do wyboru progow).
"""
import sys, os
import numpy as np, pandas as pd

PQ = sys.argv[1]
SL_ABS, TP_ABS, BE_L, BE_S, TRAIL = 292.35, 292.35, 49.7, 39.9, 34.29
COMM, LEV, MINFREE, RISK, MAXPOS, MAXOZ = 0.035, 30, 0.5, 0.177, 2, 1450


def load(months):
    dfs = [pd.read_parquet(os.path.join(PQ, f"XAUUSD_ticks_{m}.parquet"))
           for m in months if os.path.exists(os.path.join(PQ, f"XAUUSD_ticks_{m}.parquet"))]
    t = pd.concat(dfs).sort_values("timestamp_ms").reset_index(drop=True)
    return (t["timestamp_ms"].to_numpy(), t["bid"].to_numpy(), t["ask"].to_numpy())


def bars_from(ts, bid, rule):
    s = pd.Series(bid, index=pd.to_datetime(ts, unit="ms", utc=True))
    b = s.resample(rule).agg(["first", "max", "min", "last"])
    b.columns = ["open", "high", "low", "close"]
    return b.dropna()


def atr(b, n=14):
    tr = pd.concat([b["high"] - b["low"], (b["high"] - b["close"].shift()).abs(),
                    (b["low"] - b["close"].shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def sim_exit(side, entry, i0, i1, bid, ask):
    fav = bid[i0:i1] if side > 0 else ask[i0:i1]
    if len(fav) == 0:
        return entry, i0
    if side > 0:
        peak = np.maximum.accumulate(fav)
        be_on = (peak - entry) >= BE_L
        cand = np.where(be_on, peak - TRAIL, -np.inf)
        sl = np.maximum(np.maximum.accumulate(cand), entry - SL_ABS)
        hs, ht = fav <= sl, fav >= entry + TP_ABS
    else:
        peak = np.minimum.accumulate(fav)
        be_on = (entry - peak) >= BE_S
        cand = np.where(be_on, peak + TRAIL, np.inf)
        sl = np.minimum(np.minimum.accumulate(cand), entry + SL_ABS)
        hs, ht = fav >= sl, fav <= entry - TP_ABS
    i_s = int(np.argmax(hs)) if hs.any() else len(fav)
    i_t = int(np.argmax(ht)) if ht.any() else len(fav)
    if i_s <= i_t and i_s < len(fav):
        return float(sl[i_s]), i0 + i_s
    if i_t < len(fav):
        return float(entry + side * TP_ABS), i0 + i_t
    return float(fav[-1]), i1 - 1


def run(months, prem, disc, atr_mult, label):
    ts, bid, ask = load(months)
    h1 = bars_from(ts, bid, "1h")
    h4 = bars_from(ts, bid, "4h")
    d1 = bars_from(ts, bid, "1D")
    a1 = atr(h1)
    a1_med = a1.median()
    d1_ret = d1["close"].pct_change()
    equity = 10000.0
    open_pos, trades = [], []
    h1c = h1.index
    for k in range(30, len(h1c) - 1):
        now = h1c[k] + pd.Timedelta("1h")
        i_now = int(np.searchsorted(ts, int(now.value // 10 ** 6), "left"))
        if i_now >= len(ts) - 10:
            break
        for p in list(open_pos):
            if p["iex"] <= i_now:
                pnl = (p["px"] - p["entry"]) * p["side"] * p["oz"] - 2 * COMM * p["oz"]
                equity += pnl
                trades.append(pnl)
                open_pos.remove(p)
        if len(open_pos) >= MAXPOS:
            continue
        j4 = h4.index.searchsorted(now) - 1
        jd = d1.index.searchsorted(now) - 1
        if j4 < 1 or jd < 1:
            continue
        price = bid[i_now]
        rng = max(h4["high"].iloc[j4] - h4["low"].iloc[j4], 1e-9)
        pos4 = (price - h4["low"].iloc[j4]) / rng
        av = a1.iloc[k]
        if not np.isfinite(av) or av < atr_mult * a1_med:
            continue
        dr = d1_ret.iloc[jd]
        if pos4 > prem and dr < 0:
            side = -1
        elif pos4 < disc:
            side = 1
        else:
            continue
        entry = ask[i_now] if side > 0 else bid[i_now]
        oz = max(1, min(int(RISK * equity / SL_ABS), MAXOZ))
        held = sum(p["oz"] for p in open_pos)
        if (held + oz) * entry / LEV > MINFREE * equity:
            oz = int(MINFREE * equity * LEV / entry) - held
            if oz < 1:
                continue
        px, iex = sim_exit(side, entry, i_now,
                           min(i_now + 60 * 24 * 3600, len(ts)), bid, ask)
        open_pos.append(dict(side=side, oz=oz, entry=entry, iex=iex, px=px))
    for p in open_pos:
        pnl = (p["px"] - p["entry"]) * p["side"] * p["oz"] - 2 * COMM * p["oz"]
        equity += pnl
        trades.append(pnl)
    tr = np.array(trades) if trades else np.array([0.0])
    print("  {:44s} ROI={:+9.1f}%  n={:4d}  wr={:5.1f}%  koniec={:,.0f}".format(
        label, (equity / 10000 - 1) * 100, len(tr), (tr > 0).mean() * 100, equity), flush=True)


for yr in ("2022", "2023", "2024"):
    months = ["{}-{:02d}".format(yr, m) for m in range(1, 13)]
    tag = "czesciowo skazony" if yr == "2022" else "CZYSTY HOLDOUT"
    print("\n=== {} ({}); progi zamrozone z 2025/2026 ===".format(yr, tag))
    for prem, disc, am in ((0.70, 0.30, 1.0), (0.70, 0.30, 0.0), (0.60, 0.40, 1.2)):
        run(months, prem, disc, am,
            "premium>{} discount<{} atr>{}x".format(prem, disc, am))
