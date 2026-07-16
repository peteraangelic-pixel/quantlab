"""
EKSPERYMENT 4: "teorie wirow" zastosowane do rynku — uczciwy test
==================================================================
Uzytkownik prosi o zastosowanie idei z dynamiki plynow (wiry, kaskada
energii, turbulencja) do tradingu. To NIE jest z sufitu — istnieje caly
nurt "ekonofizyki" (Mantegna & Stanley; Ghashghaie et al., Nature 1996:
"Turbulent cascades in foreign exchange markets"), ktory znajdowal
ANALOGIE STATYSTYCZNE miedzy turbulencja a rynkami FX:
  - kaskada energii (duze skale -> male)  ~  kaskada informacji
    (dlugie horyzonty -> krotkie),
  - intermittency (nagle wybuchy dyssypacji)  ~  klastry zmiennosci,
  - grube ogony rozkladow przyrostow w obu systemach.

Z tych analogii budujemy HANDLOWALNE hipotezy i testujemy z kosztami,
z kontrola na szumie i z podzialem train/OOS — jak wszystko w tym projekcie.

Hipotezy (kazda ma odpowiednik "wirowy"):
  V1 ENSTROFIA/INTERMITTENCY: |zwroty| lokalnie ekstremalne = "wir"
     (skupisko dyssypacji). Po przejsciu wiru zmiennosc wraca do sredniej.
     Strategia: po barze z ekstremalna "enstrofia" (kwadrat zwrotu vs
     srednia lokalna) NIE handlujemy kierunkowo, ale testujemy czy
     nastepuje kontynuacja (wir ciagnie) czy powrot (wir sie rozpada).
  V2 KASKADA SKAL: w turbulencji energia plynie z duzych skal do malych.
     Rynkowy odpowiednik: kierunek na dlugiej skali (48h) "zasila" ruch
     na krotkiej (4h). Strategia: graj w kierunku dlugiej skali, gdy
     krotka skala robi korekte (pullback w kaskadzie).
  V3 STRUKTURA FUNKCJI (scaling): w turbulencji S_q(tau) ~ tau^zeta(q).
     Mierzymy wykladnik Hursta H na oknie kroczacym: H>0.5 = persystencja
     ("laminarny przeplyw", trend), H<0.5 = antypersystencja ("turbulentne
     mieszanie", mean-reversion). Strategia: momentum gdy H wysoki,
     fade gdy H niski — przelacznik rezimu wprost z teorii skalowania.

Dane: XAUUSD H1 2022-2026 (plik uzytkownika; EURUSD nie mamy tickowo,
zloto jest instrumentem projektu). Koszty 0.47 $/oz RT. Split:
TRAIN 2022-2023 (dobor progow NIE jest robiony - progi a priori z teorii),
raportujemy TRAIN i OOS 2024-2026 OSOBNO. Kontrola: ta sama analiza na
bladzeniu losowym.
"""
import numpy as np
import pandas as pd

COST = 0.47
df = pd.read_csv("/home/user/uploads/xauusd-h1-bid-2022-01-01-2026-07-10.csv")
df["ts"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
flat = (df.open == df.high) & (df.high == df.low) & (df.low == df.close)
df = df.loc[~flat].reset_index(drop=True)
C = df.close.to_numpy()
TS = df.ts.to_numpy()

rng = np.random.default_rng(123)
r_real = np.diff(np.log(C))
RW = C[0] * np.exp(np.concatenate([[0], np.cumsum(
    rng.normal(0, r_real.std(), size=len(C) - 1))]))

split_idx = int((df.ts < pd.Timestamp("2024-01-01", tz="UTC")).sum())

def hurst_rs(x):
    """Prosty estymator Hursta (agregacja wariancji) na krotkim oknie."""
    n = len(x)
    if n < 32:
        return 0.5
    scales = [1, 2, 4, 8]
    vs = []
    for s in scales:
        m = n // s
        agg = x[:m * s].reshape(m, s).sum(axis=1)
        if len(agg) > 2 and agg.std() > 0:
            vs.append(np.var(agg))
        else:
            return 0.5
    # var(tau) ~ tau^{2H}  -> nachylenie log-log / 2
    sl = np.polyfit(np.log(scales), np.log(vs), 1)[0]
    return sl / 2.0

def run_strategy(c, signals, hold, label, split):
    """signals: lista (index, direction). Zwraca wyniki train/oos."""
    res = {"train": [], "oos": []}
    last_exit = -1
    for i, d in signals:
        if i <= last_exit or i + hold >= len(c):
            continue
        pnl = d * (c[i + hold] - c[i]) - COST
        (res["train"] if i < split else res["oos"]).append(pnl)
        last_exit = i + hold
    out = {}
    for k, v in res.items():
        v = np.array(v)
        if len(v) > 2:
            out[k] = (len(v), v.mean(), v.mean() / (v.std() / np.sqrt(len(v))))
        else:
            out[k] = (len(v), np.nan, np.nan)
    return label, out

def analyze(c, split, tag):
    n = len(c)
    d1 = np.diff(c)
    lr = np.diff(np.log(c))
    print(f"\n===== {tag} =====")
    results = []

    # --- V1: enstrofia (kwadrat zwrotu vs srednia krocząca 48) ---
    ens = lr ** 2
    ens_ma = pd.Series(ens).rolling(48).mean().to_numpy()
    sig_cont, sig_rev = [], []
    for i in range(50, n - 9):
        if ens[i - 1] > 5.0 * ens_ma[i - 2]:          # "wir": 5x srednia
            direction = np.sign(d1[i - 1])
            sig_cont.append((i, direction))            # kontynuacja
            sig_rev.append((i, -direction))            # rozpad wiru
    results.append(run_strategy(c, sig_cont, 4, "V1a wir-kontynuacja (4h)", split))
    results.append(run_strategy(c, sig_rev, 4, "V1b wir-rozpad/fade (4h)", split))

    # --- V2: kaskada skal (48h kierunek + 4h korekta) ---
    sig_casc = []
    for i in range(50, n - 9):
        big = c[i - 1] - c[i - 49]                     # skala duza 48h
        small = c[i - 1] - c[i - 5]                    # skala mala 4h
        if abs(big) > 0 and np.sign(small) == -np.sign(big):
            sig_casc.append((i, np.sign(big)))         # pullback w kaskadzie
    results.append(run_strategy(c, sig_casc, 8, "V2 kaskada: trend48+pullback4 (8h)", split))

    # --- V3: rezim Hursta (okno 128, progi a priori 0.55/0.45) ---
    sig_mom, sig_fade = [], []
    step = 8
    for i in range(160, n - 9, step):
        H = hurst_rs(lr[i - 128:i - 1])
        direction = np.sign(c[i - 1] - c[i - 25])
        if direction == 0:
            continue
        if H > 0.55:
            sig_mom.append((i, direction))             # laminarnie: momentum
        elif H < 0.45:
            sig_fade.append((i, -direction))           # turbulentnie: fade
    results.append(run_strategy(c, sig_mom, 8, "V3a H>0.55 momentum (8h)", split))
    results.append(run_strategy(c, sig_fade, 8, "V3b H<0.45 fade (8h)", split))

    hdr = f"{'strategia':38s} | {'TRAIN: N / PnL / t':>26s} | {'OOS: N / PnL / t':>26s}"
    print(hdr); print("-" * len(hdr))
    for label, out in results:
        tr, oo = out["train"], out["oos"]
        print(f"{label:38s} | {tr[0]:5d} {tr[1]:+8.3f} {tr[2]:+6.2f}    | "
              f"{oo[0]:5d} {oo[1]:+8.3f} {oo[2]:+6.2f}")
    return results

real = analyze(C, split_idx, "ZLOTO (real)")
ctrl = analyze(RW, split_idx, "KONTROLA: bladzenie losowe")

print("""
Czytanie: PnL = sredni wynik $/oz na transakcje PO kosztach (0.47).
|t|>2 nominalnie istotne; wymagamy zgodnosci znaku TRAIN i OOS oraz
braku efektu w kontroli. Progi (5x enstrofia, H 0.55/0.45, okna 48/4/128)
sa a priori z literatury turbulencji — NIE strojone na danych.""")
