# Etap 2 intraday: stare metody × nowe dane M1/M5/M15 (2026-07-19)

Życzenie usera: wziąć to, co powstało przed B3 (metody quantlabu +
gold-ai-trader), dostosować do świeżo pobranych barów śróddziennych
i sprawdzić, czy „na M1 da się coś zarobić". Prerejestracja hipotez,
parametrów i kryteriów: `experiments.jsonl` (wpisy 2026-07-19).

## Nowe dane (Open API, `backfill --period`)

| okres | zasięg | uwagi |
|---|---|---|
| M1 | 2024-01 → 2026-07 | ~5,9 mln barów, 6 symboli (Etap 1) |
| M5 | 2013-01 → 2026-07 | ~4,3 mln barów; BTC od 2018 |
| M15 | 2013-01 → 2026-07 | ~1,55 mln barów |

XTIUSD: demo nie zwraca żadnych barów intraday (spójne z martwym
streamem) — poza badaniem. Sondy głębokości: M5/M15 istnieją od ~2013,
w 2010 już nie. Dane lokalnie w `data/bars_{m1,m5,m15}_research`
głównego checkoutu (gitignored).

Wybór metod: rekonesans DECISIONS.md + gold-ai-trader. Metody OBALONE
(AI-trener, best-of-N, reward-RL, makro-prognozy, rodzina B3, ATR-grid
„bez płaskowyżu", trend_follower 2× oblany) — pominięte zgodnie z
zasadą „nie wracamy bez nowego źródła sygnału". Testowane: jedyna
potwierdzona regularność (metronom zmienności) jako TIMING + baseline
ML na pierwszej porządnej próbie intraday + selektywny fakeout z Etapu 1.

## T1 — baseline LGBM walk-forward (M15 i M5, 2013–2026)

Maszyneria Etapu 2 (cechy przyczynowe + etykieta wykonywalna ask/bid,
foldy roczne, embargo ≥ horyzont 12 barów). **Wynik M15: IC ≈ 0
wszędzie; kryterium (IC>0 w ≥75% foldów obu połów + decyle netto>0)
nie spełnione u nikogo.** Najbliżej BTCUSD: IC +0.0141, dodatni w
83%/69% foldów — ślad struktury, ale decylowe strategie po kosztach
ujemne. Spójne z ticklag: sygnał istnieje poniżej progu kosztów CFD.

**M5 (2013–2026): ten sam obraz, wyraźniejszy.** IC dodatnie u 6/6
symboli (EURUSD +0.0183, BTC +0.0148, USDJPY +0.0147), w pierwszych
połowach 73–100% foldów dodatnich — struktura na M5 jest NAJMOCNIEJSZA
ze wszystkich osi, jakie badaliśmy. Ale progi prereg (75%/75%) padają
w drugich połowach (47–68%), a decylowe strategie netto są ujemne
u WSZYSTKICH — po spreadzie nie zostaje nic.

## T2 — metronom jako timing kierunkowy (M1 2024–2026)

Kontynuacja kierunku pierwszych 15 min okna zmienności (follow):
**ujemna na wszystkich 6 symbolach** (np. XAUUSD −216/−162,
BTC −41k/−60k). Kontrola fade (lustro) wyszła DODATNIA na BTC
(+3218/+23327) — obserwacja post-hoc na ramieniu kontrolnym, więc
prerejestrowaliśmy konfirmację na świeżej osi PRZED obejrzeniem M5:

**KONFIRMACJA OBLANA.** Fade na M5 2018–2023 (dane nigdy nie oglądane):
BTCUSD **−32419/−2677**, NAS100 **−3934/−2396**, hit ~50–52%, nie bije
kontroli przesuniętego kalendarza, 2× koszt podwaja straty. Dodatni fade
z M1 2024–26 był artefaktem reżimu (chop BTC), nie regularnością.
Lekcja protokolarna: dodatni wynik na ramieniu kontrolnym ZAWSZE
wymaga konfirmacji na świeżej osi, zanim stanie się hipotezą.

## T3 — fakeout × maska metronomu (M1 2024–2026)

Bramkowanie wejść fakeout do okien [start−30 min, koniec+60 min]:
liczba transakcji spada ~2,5×, straty maleją wszędzie (BTC −14,3k →
−8,7k; USDJPY −9,6 → −0,8; US500 −556 → −297 łącznie), NAS100 gated
**+524/+430, odporny na 2× koszt (+398/+331)** — ale kryterium „bij
pasywa" znów oblane (AL 1865/7224). Maska metronomu to dobry FILTR
REDUKCJI SZKÓD, nie generator przewagi.

## Werdykt Etapu 2

**Na M1/M5/M15 po kosztach CFD nie znaleźliśmy nic grywalnego.**
Trzy niezależne podejścia (ML, timing metronomem, selektywne wybicia
z maską) + konfirmacja jedynego „dodatniego" śladu na świeżej osi —
wszystko zbiega do tego samego obrazu, co ticklag i cała seria:
struktura statystyczna intraday istnieje (IC BTC, lead-lag sekundowy),
ale jest o rząd wielkości mniejsza od spreadu. Metronom pozostaje tym,
czym był: kalendarzem CZASU zmienności (do masek ryzyka i modeli
kosztów), nie źródłem kierunku.

Wartość trwała: `backfill --period` + lokalna baza M1/M5/M15 od 2013
(~12 mln barów) + moduły `intraday_metronome.py`/`intraday_lgbm.py`
z testami — gotowe do Etapu 3 (hybrydy + LLM-klasyfikator kontekstu)
i do każdej przyszłej hipotezy intraday.

## Dopełnienie: T2/T3 na pełnym M5 (2013–2026)

- T2: follow ujemny 6/6, fade ujemny lub niestabilny (BTC −36k/+21k) —
  potwierdzenie werdyktu konfirmacji na całej osi.
- T3: bramkowany fakeout znowu jedyna „żywa" komórka — **BTCUSD
  +3162/+2172 netto w obu połowach**, NAS100 +65/+271; ale AL na BTC
  +10,6k/+10,8k — selektywność przeżywa koszty i nadal nie bije
  pasywnej bety. Wzorzec identyczny jak w Etapie 1.
