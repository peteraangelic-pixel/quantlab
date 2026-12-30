"""
EKSPERYMENT 7: okna duzych ruchow — skan wielosymbolowy
========================================================
Ta sama metoda co dla zlota (ostatni rok, H1, duze ruchy = |log-ret| > 4x
rolling sigma 168h), rozszerzona na 6 symboli + zloto jako odniesienie.

Predykcje ZAREJESTROWANE PRZED uruchomieniem (poprzednia wiadomosc):
  P1 EURUSD/USDJPY: koncentracja 12-15 UTC (moze ostrzejsza niz zloto)
  P2 SP500/NASDAQ: dwa piki - publikacje 12:30-14:00 + otwarcie kasowe
     13:30 UTC (lato) i ogon na zamknieciu 20:00
  P3 ropa (WTI): pik srodowy ~14:30 UTC (zapasy EIA) + okno makro
  P4 BTC: test krytyczny - 24/7 bez wlasnego kalendarza; jesli pik
     12-15 UTC, to makro USA jest metronomem wszystkiego
"""
import numpy as np
import pandas as pd

FILES = {
    "XAUUSD":  "/home/user/uploads/xauusd-h1-bid-2022-01-01-2026-07-10.csv",
    "EURUSD":  "/home/user/uploads/eurusd_h1_bid_20150101_20260715.csv",
    "USDJPY":  "/home/user/uploads/usdjpy_h1_bid_20150101_20260715.csv",
    "SP500":   "/home/user/uploads/usa500idxusd_h1_bid_20150101_20260715.csv",
    "NASDAQ":  "/home/user/uploads/usatechidxusd_h1_bid_20150101_20260715.csv",
    "WTI":     "/home/user/uploads/lightcmdusd_h1_bid_20150101_20260715.csv",
    "BTCUSD":  "/home/user/uploads/btcusd_h1_bid_20180101_20260715.csv",
}

def scan(name, path):
    df = pd.read_csv(path)
    df["ts"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    flat = (df.open == df.high) & (df.high == df.low) & (df.low == df.close)
    n_flat = int(flat.sum())
    df = df.loc[~flat].reset_index(drop=True)
    last = df[df.ts >= df.ts.max() - pd.Timedelta(days=365)].reset_index(drop=True)
    C = last.close.to_numpy()
    lr = np.diff(np.log(C))
    sd = pd.Series(lr).rolling(168).std().to_numpy()
    big = np.nonzero(np.abs(lr[168:]) > 4 * sd[167:-1])[0] + 168
    ts_big = last.ts.iloc[big + 1]
    hours = ts_big.dt.hour.value_counts().sort_index()
    dows = ts_big.dt.dayofweek.value_counts().sort_index()
    win = int(hours.reindex(range(12, 16), fill_value=0).sum())
    total = len(big)
    return {
        "name": name, "bars": len(C), "flat_pct": 100 * n_flat / (len(df) + n_flat),
        "n_big": total, "hours": hours, "dows": dows,
        "win_12_15": win, "win_pct": 100 * win / total if total else 0,
    }

results = [scan(n, p) for n, p in FILES.items()]

print("=" * 78)
print("OKNA DUZYCH RUCHOW (>4 sigma H1), ostatni rok, per symbol")
print("=" * 78)
print(f"{'symbol':8s} {'bary/rok':>8s} {'flat%':>6s} {'N duzych':>9s} "
      f"{'w 12-15 UTC':>12s} {'udzial':>7s}  baza losowa=4h/24h=16.7%")
for r in results:
    print(f"{r['name']:8s} {r['bars']:8d} {r['flat_pct']:5.1f}% {r['n_big']:9d} "
          f"{r['win_12_15']:12d} {r['win_pct']:6.1f}%")

print()
for r in results:
    print(f"--- {r['name']} — rozklad po godzinie UTC "
          f"(N={r['n_big']}, 12-15 UTC: {r['win_pct']:.0f}%) ---")
    hrs = r["hours"]
    mx = hrs.max() if len(hrs) else 1
    for h in range(24):
        n = int(hrs.get(h, 0))
        if n:
            mark = " <API/EIA sroda" if (r['name'] == 'WTI' and h in (14, 15)) else ""
            print(f"  {h:02d}:00 {n:3d} {'#' * int(40 * n / mx)}{mark}")
    if r["name"] == "WTI":
        print("  dni tygodnia (0=pn):",
              {int(k): int(v) for k, v in r["dows"].items()})
print()
print("BTC dni tygodnia (0=pn):",
      {int(k): int(v) for k, v in results[-1]["dows"].items()})
