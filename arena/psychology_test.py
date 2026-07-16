"""
EKSPERYMENT 3: czy "psychologia tlumu" na wykresie zlota jest przewidywalna?
=============================================================================
Testujemy DOKLADNIE te wzorce, ktore opisal uzytkownik:

  H1: "jak nagle swieca leci do gory, ludzie kupuja szybko i mozna to
      wykorzystac"  -> czy po duzej swiecy ruch KONTYNUUJE (momentum)?
  H2: "po dlugich wzrostach sie zatrzymuje... ludzie rzucaja sie na
      sprzedaz"     -> czy po dlugiej serii wzrostow oplaca sie FADE (short)?
  H3: rozszerzenie H2: po silnym rajdzie 48h (>2 sigma) — czy przychodzi
      odwrot, ktory da sie zagrac?

Dane: realne XAUUSD H1 (Dukascopy 2022-2026, filtr flat), CALY okres.
Koszty: Pepperstone 0.47 $/oz RT. Kontrola: te same testy na bladzeniu
losowym o tej samej zmiennosci (jesli "wzorzec psychologiczny" wystepuje
takze w szumie — to nie psychologia, tylko artefakt).
"""
import numpy as np
import pandas as pd

COST = 0.47
df = pd.read_csv("/home/user/uploads/xauusd-h1-bid-2022-01-01-2026-07-10.csv")
df["ts"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
flat = (df.open == df.high) & (df.high == df.low) & (df.low == df.close)
df = df.loc[~flat].reset_index(drop=True)
C = df.close.to_numpy()

rng = np.random.default_rng(123)
r1_real = np.diff(np.log(C))
RW = C[0] * np.exp(np.concatenate([[0], np.cumsum(
    rng.normal(0, r1_real.std(), size=len(C) - 1))]))

def fwd_move(c, i, h):
    return c[i + h] - c[i] if i + h < len(c) else np.nan

def report(name, c):
    out = []
    n = len(c)
    d1 = np.diff(c)                       # $ zmiana per bar
    sd48 = pd.Series(d1).rolling(48).std().to_numpy()

    # --- H1: duza swieca (>2 sigma) -> graj W KIERUNKU swiecy, hold 4h
    sig, pnl = [], []
    for i in range(49, n - 5):
        if abs(d1[i - 1]) > 2 * sd48[i - 2]:
            direction = np.sign(d1[i - 1])
            m = fwd_move(c, i, 4)
            if not np.isnan(m):
                pnl.append(direction * m - COST)
    pnl = np.array(pnl)
    out.append(("H1 momentum po duzej swiecy (hold 4h)", len(pnl),
                pnl.mean() if len(pnl) else np.nan,
                pnl.mean() / (pnl.std() / np.sqrt(len(pnl))) if len(pnl) > 2 else np.nan))

    # --- H2: >=5 wzrostowych barow z rzedu -> SHORT (fade), hold 4h
    up = (d1 > 0).astype(int)
    streak = np.zeros(len(d1), dtype=int)
    for i in range(1, len(d1)):
        streak[i] = streak[i - 1] + 1 if up[i] else 0
    pnl2 = []
    for i in range(5, n - 5):
        if streak[i - 1] >= 5:
            m = fwd_move(c, i, 4)
            if not np.isnan(m):
                pnl2.append(-m - COST)         # short
    pnl2 = np.array(pnl2)
    out.append(("H2 fade po serii >=5 wzrostow (short 4h)", len(pnl2),
                pnl2.mean() if len(pnl2) else np.nan,
                pnl2.mean() / (pnl2.std() / np.sqrt(len(pnl2))) if len(pnl2) > 2 else np.nan))

    # --- H2b: to samo ale FOLLOW (long) — sprawdzamy czy tlum ma racje
    pnl2b = -pnl2 - 2 * 0                       # long = -(short pnl) - koszty juz sa
    pnl2b = np.array([-p - 2 * COST for p in pnl2])   # odwroc i skoryguj koszt raz
    out.append(("H2b follow po serii >=5 wzrostow (long 4h)", len(pnl2b),
                pnl2b.mean() if len(pnl2b) else np.nan,
                pnl2b.mean() / (pnl2b.std() / np.sqrt(len(pnl2b))) if len(pnl2b) > 2 else np.nan))

    # --- H3: rajd 48h > +2 sigma zwrotow 48h -> SHORT (exhaustion), hold 8h
    r48 = c[48:] - c[:-48]
    m48, s48 = np.nanmean(r48), np.nanstd(r48)
    pnl3 = []
    for i in range(96, n - 9):
        if r48[i - 48] > m48 + 2 * s48:
            m = fwd_move(c, i, 8)
            if not np.isnan(m):
                pnl3.append(-m - COST)
    pnl3 = np.array(pnl3)
    out.append(("H3 short po rajdzie 48h >2sigma (hold 8h)", len(pnl3),
                pnl3.mean() if len(pnl3) else np.nan,
                pnl3.mean() / (pnl3.std() / np.sqrt(len(pnl3))) if len(pnl3) > 2 else np.nan))

    print(f"\n--- {name} ---")
    print(f"{'wzorzec':48s} {'N':>6s} {'sr. PnL $/oz':>13s} {'t-stat':>7s}")
    for nm, N, mu, t in out:
        print(f"{nm:48s} {N:6d} {mu:+13.3f} {t:+7.2f}")
    return out

print("=" * 80)
print("TEST 'PSYCHOLOGII TLUMU' — realne zloto vs kontrola (szum), koszty 0.47$/oz")
print("=" * 80)
real = report("ZLOTO (real, 2022-2026, H1)", C)
ctrl = report("KONTROLA: bladzenie losowe (ta sama zmiennosc)", RW)

print("""
Czytanie: sr. PnL $/oz = srednia na transakcje PO kosztach (1 oz).
|t| > 2 = nominalnie istotne. Jesli wzorzec 'dziala' na zlocie ale nie
w szumie -> moze byc realny. Jesli podobny w obu -> artefakt/szum.
Swap pominiety (zawyza wyniki short/long trzymane przez rollover).""")
