"""
EKSPERYMENT 2: czy "prawdziwe ML" (rosnaca pojemnosc modelu) znajduje edge
na zlocie H1 — czy tylko coraz doskonalej dopasowuje sie do szumu?
===========================================================================
Testujemy TĘ SAMĄ tezę co w evolve_bots.py, ale zamiast ewolucji 4 parametrów
— prawdziwe modele ML o rosnącej pojemności:

  1. Regresja logistyczna  (~20 parametrów)      - mała pojemność
  2. Random Forest płytki  (~10^3 efekt. param.)  - średnia
  3. Random Forest głęboki (~10^5)                - duża
  4. Gradient Boosting     (~10^4)                - duża, sekwencyjna
  5. Sieć neuronowa MLP    (~10^4 wag)            - duża, nieliniowa

Zadanie: klasyfikacja kierunku następnych 4h (H1, horyzont 4 barów) z 20 cech
technicznych (zwroty, momentum, vol, RSI-podobne, pozycja w zakresie itd.).

Protokół identyczny jak w projekcie Gold Agent:
  TRAIN 2022-2023  /  OOS 2024-2026 (nigdy niewidziane)
  + KONTROLA: te same modele na błądzeniu losowym o tej samej zmienności.

Miary: accuracy IN/OOS oraz PnL strategii "graj zgodnie z predykcją"
z realnymi kosztami Pepperstone 0.47 $/oz RT. Swap pominięty (zawyża wynik).
"""
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import RandomForestClassifier, GradientBoostingClassifier
from sklearn.neural_network import MLPClassifier
from sklearn.preprocessing import StandardScaler

SEED = 42
COST = 0.47          # $/oz RT
HORIZON = 4          # bary H1

# ---------- dane ----------
df = pd.read_csv("/home/user/uploads/xauusd-h1-bid-2022-01-01-2026-07-10.csv")
df["ts"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
flat = (df.open == df.high) & (df.high == df.low) & (df.low == df.close)
df = df.loc[~flat].reset_index(drop=True)

def make_features(close, high, low):
    c = pd.Series(close); h = pd.Series(high); l = pd.Series(low)
    r1 = c.pct_change()
    feats = {}
    for k in (1, 2, 4, 8, 16, 32):
        feats[f"ret_{k}"] = c.pct_change(k)
    for k in (8, 24, 48):
        feats[f"vol_{k}"] = r1.rolling(k).std()
        feats[f"mom_z_{k}"] = (c - c.rolling(k).mean()) / (c.rolling(k).std() + 1e-12)
    for k in (14, 28):
        d = c.diff()
        up = d.clip(lower=0).rolling(k).mean()
        dn = (-d.clip(upper=0)).rolling(k).mean()
        feats[f"rsi_{k}"] = up / (up + dn + 1e-12)
    for k in (24, 48):
        hh = h.rolling(k).max(); ll = l.rolling(k).min()
        feats[f"pos_{k}"] = (c - ll) / (hh - ll + 1e-12)
    feats["hour_sin"] = np.sin(2*np.pi*pd.Series(range(len(c)))%24/24)
    X = pd.DataFrame(feats)
    y = (c.shift(-HORIZON) > c).astype(int)          # kierunek za 4 bary
    fwd = (c.shift(-HORIZON) - c)                    # ruch $ za 4 bary
    return X, y, fwd

X, y, fwd = make_features(df.close.to_numpy(), df.high.to_numpy(), df.low.to_numpy())
mask_tr = (df.ts >= "2022-01-01") & (df.ts < "2024-01-01")
mask_os = (df.ts >= "2024-01-01")
valid = X.notna().all(axis=1) & y.notna() & fwd.notna()

Xtr, ytr, ftr = X[mask_tr & valid], y[mask_tr & valid], fwd[mask_tr & valid]
Xos, yos, fos = X[mask_os & valid], y[mask_os & valid], fwd[mask_os & valid]

# kontrola: random walk o tej samej zmiennosci
rng = np.random.default_rng(123)
c_tr = df.close[mask_tr].to_numpy()
rw = c_tr[0] * np.exp(np.cumsum(rng.normal(0, pd.Series(c_tr).pct_change().std(),
                                           size=len(df))))
Xrw, yrw, frw = make_features(rw, rw*1.0005, rw*0.9995)
Xrw_tr, yrw_tr = Xrw[mask_tr & valid], yrw[mask_tr & valid]
Xrw_os, yrw_os, frw_os = Xrw[mask_os & valid], yrw[mask_os & valid], frw[mask_os & valid]

def pnl_of(pred, fwd_moves):
    # non-overlapping: gramy co HORIZON barow
    take = np.arange(0, len(pred), HORIZON)
    d = np.where(pred[take] == 1, 1.0, -1.0)
    return float(np.sum(d * fwd_moves.to_numpy()[take]) - COST * len(take)), len(take)

models = [
    ("LogReg (~20 par.)",
     lambda: LogisticRegression(max_iter=2000, random_state=SEED)),
    ("RF plytki (d=3, ~1k)",
     lambda: RandomForestClassifier(n_estimators=100, max_depth=3, random_state=SEED, n_jobs=-1)),
    ("RF gleboki (d=None, ~100k)",
     lambda: RandomForestClassifier(n_estimators=300, max_depth=None, random_state=SEED, n_jobs=-1)),
    ("GradBoost (~10k)",
     lambda: GradientBoostingClassifier(n_estimators=200, max_depth=4, random_state=SEED)),
    ("MLP 64x32 (~10k wag)",
     lambda: MLPClassifier(hidden_layer_sizes=(64, 32), max_iter=400, random_state=SEED)),
]

sc = StandardScaler().fit(Xtr)
sc_rw = StandardScaler().fit(Xrw_tr)

print("=" * 88)
print(f"ML na ZLOCIE H1: TRAIN 2022-23 (n={len(Xtr)})  OOS 2024-26 (n={len(Xos)})")
print(f"baza OOS (zawsze-long accuracy): {yos.mean():.3f}")
print("=" * 88)
print(f"{'model':28s} {'acc IN':>7s} {'acc OOS':>8s} {'PnL IN $/oz':>12s} {'PnL OOS $/oz':>13s} {'N OOS':>6s}")
rows = []
for name, mk in models:
    m = mk()
    Xtr_ = sc.transform(Xtr) if "MLP" in name or "LogReg" in name else Xtr.to_numpy()
    Xos_ = sc.transform(Xos) if "MLP" in name or "LogReg" in name else Xos.to_numpy()
    m.fit(Xtr_, ytr)
    acc_in = m.score(Xtr_, ytr)
    acc_os = m.score(Xos_, yos)
    pnl_in, _ = pnl_of(m.predict(Xtr_), ftr)
    pnl_os, n_os = pnl_of(m.predict(Xos_), fos)
    rows.append((name, acc_in, acc_os, pnl_in, pnl_os))
    print(f"{name:28s} {acc_in:7.3f} {acc_os:8.3f} {pnl_in:+12.1f} {pnl_os:+13.1f} {n_os:6d}")

print()
print("=" * 88)
print("KONTROLA: te same modele na BLADZENIU LOSOWYM (nie ma sie czego nauczyc)")
print("=" * 88)
print(f"{'model':28s} {'acc IN':>7s} {'acc OOS':>8s}")
for name, mk in models:
    m = mk()
    Xtr_ = sc_rw.transform(Xrw_tr) if "MLP" in name or "LogReg" in name else Xrw_tr.to_numpy()
    Xos_ = sc_rw.transform(Xrw_os) if "MLP" in name or "LogReg" in name else Xrw_os.to_numpy()
    m.fit(Xtr_, yrw_tr)
    print(f"{name:28s} {m.score(Xtr_, yrw_tr):7.3f} {m.score(Xos_, yrw_os):8.3f}")

print()
print("Interpretacja: jesli acc IN rosnie z pojemnoscia modelu, a acc OOS")
print("zostaje ~0.5 (i PnL OOS ujemny po kosztach) — wieksza inteligencja")
print("kupuje lepsze dopasowanie do przeszlosci, nie lepsza przyszlosc.")
