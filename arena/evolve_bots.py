"""
EKSPERYMENT: ewolucyjne "boty uczące się" na złocie (à la gra Keiwana Evolution)
=================================================================================
Pytanie użytkownika: odpalić równolegle populację prostych botów ML/ewolucyjnych,
niech się uczą na ruchach złota, selekcja najlepszych, klonowanie, kolejne rundy
— i zobaczyć, co z tego wychodzi.

Zamiast 30-60 min "live" (N za małe, by cokolwiek wnioskować) używamy REALNYCH
danych: Dukascopy XAUUSD H1 bid 2022-2026 (plik użytkownika, zweryfikowany
w projekcie Gold Agent) — to jest odtworzenie tygodni/miesięcy handlu, nie minut.

Protokół (uczciwy, z kontrolą):
  ARENA A (real): ewolucja na złocie 2022-2023 (TRAIN), champion testowany
                  na 2024-2026 (OOS) — dane, których ewolucja nigdy nie widziała.
  ARENA B (kontrola): ta sama ewolucja na SZTUCZNYM błądzeniu losowym o tej samej
                  zmienności. Jeśli "nauka" znajdzie zysk także w czystym szumie,
                  to selekcja mierzy dopasowanie do szumu, nie umiejętność.

Bot (genom): momentum/fade na H1
  L  - lookback barów (2-48)
  t  - próg wejścia w jednostkach rolling std (0.1-3.0)
  f  - kierunek: +1 podążaj za ruchem, -1 graj przeciw
  H  - czas trzymania w barach (1-8)  [intraday; swap pominięty = wynik ZAWYŻONY]

Koszty realne (Pepperstone, zweryfikowane w projekcie):
  spread 0.40 $/oz RT + prowizja $7/lot RT = 0.47 $/oz na transakcję.
Sizing: 1 oz (wyniki x100 = 1 lot).

Ewolucja: populacja 48, elita 8, mutacja gaussowska, 12 pokoleń, seed=42.
"""
import numpy as np
import pandas as pd

SEED = 42
POP, ELITE, GENS = 48, 8, 12
COST_PER_OZ_RT = 0.47  # spread 0.40 + commission 0.07 ($7/lot/100oz)

rng = np.random.default_rng(SEED)

# ---------------- dane ----------------
df = pd.read_csv("/home/user/uploads/xauusd-h1-bid-2022-01-01-2026-07-10.csv")
df["ts"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
# filtr flat barów (padding weekendowy - ustalenie z projektu: 32.6% pliku)
flat = (df.open == df.high) & (df.high == df.low) & (df.low == df.close)
df = df.loc[~flat].reset_index(drop=True)

train = df[(df.ts >= "2022-01-01") & (df.ts < "2024-01-01")].reset_index(drop=True)
oos   = df[(df.ts >= "2024-01-01")].reset_index(drop=True)

def arrays(d):
    return d.open.to_numpy(), d.close.to_numpy()

TRO, TRC = arrays(train)
OSO, OSC = arrays(oos)

# kontrola: błądzenie losowe o tej samej zmienności i starcie co TRAIN
tr_ret = np.diff(np.log(TRC))
rw_rng = np.random.default_rng(123)
rw_log = np.cumsum(rw_rng.normal(tr_ret.mean()*0, tr_ret.std(), size=len(TRC)-1))
RWC = TRC[0] * np.exp(np.concatenate([[0.0], rw_log]))
RWO = np.concatenate([[RWC[0]], RWC[:-1]])  # open ~ poprzedni close (uproszczenie)

# ---------------- silniczek oceny ----------------
def evaluate(genome, O, C):
    L, t, f, H = genome
    L, H = int(L), int(H)
    n = len(C)
    if n <= L + H + 2:
        return 0.0, 0
    mom = C[L:] - C[:-L]                      # momentum L barów
    # rolling std przyrostów 1-barowych w oknie L (przybliżenie zmienności)
    d1 = np.abs(np.diff(C))
    roll = pd.Series(d1).rolling(L).mean().to_numpy()
    thr = t * roll[L-1:] * np.sqrt(L)
    sig_idx = np.nonzero(np.abs(mom) > thr)[0] + L   # indeks bara sygnału
    pnl, trades, last_exit = 0.0, 0, -1
    for i in sig_idx:
        if i <= last_exit or i + 1 + H >= n:
            continue
        direction = f * np.sign(mom[i - L])
        entry = O[i + 1]
        exit_ = C[i + 1 + H - 1]
        pnl += direction * (exit_ - entry) - COST_PER_OZ_RT
        trades += 1
        last_exit = i + H
    return pnl, trades

def random_genome(r):
    return np.array([r.integers(2, 49), r.uniform(0.1, 3.0),
                     r.choice([-1.0, 1.0]), r.integers(1, 9)], dtype=float)

def mutate(g, r):
    g = g.copy()
    g[0] = np.clip(round(g[0] + r.normal(0, 4)), 2, 48)
    g[1] = np.clip(g[1] + r.normal(0, 0.3), 0.1, 3.0)
    if r.random() < 0.15: g[2] = -g[2]
    g[3] = np.clip(round(g[3] + r.normal(0, 1)), 1, 8)
    return g

def evolve(O, C, label):
    r = np.random.default_rng(SEED)
    pop = [random_genome(r) for _ in range(POP)]
    history = []
    for gen in range(GENS):
        scored = sorted(((evaluate(g, O, C)[0], tuple(g)) for g in pop),
                        key=lambda x: -x[0])
        best = scored[0]
        history.append(best[0])
        elite = [np.array(g) for _, g in scored[:ELITE]]
        pop = elite + [mutate(elite[r.integers(0, ELITE)], r)
                       for _ in range(POP - ELITE)]
        print(f"  [{label}] pokolenie {gen+1:2d}: najlepszy fitness = "
              f"${best[0]:+9.2f}/oz  (${best[0]*100:+11.0f}/lot)")
    champ = np.array(scored[0][1])
    return champ, history

print("=" * 76)
print("ARENA A: ewolucja na REALNYM złocie H1 (TRAIN 2022-2023, "
      f"{len(TRC)} barów po filtrze flat)")
print("=" * 76)
champA, histA = evolve(TRO, TRC, "GOLD")
pnlA_tr, nA_tr = evaluate(champA, TRO, TRC)
pnlA_os, nA_os = evaluate(champA, OSO, OSC)

print()
print("=" * 76)
print(f"ARENA B (KONTROLA): ta sama ewolucja na BŁĄDZENIU LOSOWYM "
      f"(szum, {len(RWC)} barów)")
print("=" * 76)
champB, histB = evolve(RWO, RWC, "RANDOM")
pnlB_tr, nB_tr = evaluate(champB, RWO, RWC)

print()
print("=" * 76)
print("WYNIKI")
print("=" * 76)
L, t, f, H = champA
print(f"Champion ZŁOTA: L={int(L)} barów, próg={t:.2f}σ, "
      f"{'momentum' if f > 0 else 'kontrarian'}, hold={int(H)}h")
print(f"  TRAIN 2022-23 : {nA_tr:5d} transakcji, net ${pnlA_tr:+9.2f}/oz  "
      f"(${pnlA_tr*100:+11.0f}/lot)")
print(f"  OOS   2024-26 : {nA_os:5d} transakcji, net ${pnlA_os:+9.2f}/oz  "
      f"(${pnlA_os*100:+11.0f}/lot)   <-- dane nigdy nie widziane")
kosztA_os = nA_os * COST_PER_OZ_RT
print(f"  koszty zapłacone OOS: ${kosztA_os:,.0f}/oz (${kosztA_os*100:,.0f}/lot)")
L, t, f, H = champB
print(f"Champion SZUMU: L={int(L)}, próg={t:.2f}σ, "
      f"{'momentum' if f > 0 else 'kontrarian'}, hold={int(H)}h")
print(f"  TRAIN (szum)  : {nB_tr:5d} transakcji, net ${pnlB_tr:+9.2f}/oz  "
      f"(${pnlB_tr*100:+11.0f}/lot)")
print()
print("Krzywa 'nauki' (najlepszy fitness w pokoleniu, $/oz):")
print("  GOLD  :", " ".join(f"{v:+7.1f}" for v in histA))
print("  RANDOM:", " ".join(f"{v:+7.1f}" for v in histB))
