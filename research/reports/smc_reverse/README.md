# Odtworzenie reguły wejścia Smart_Trade_H4 (2026-07-25)

Pytanie użytkownika: „spróbuj odtworzyć działanie tego cBota oryginalnego".

Bot jest zaszyfrowany (DRM cTrader — nie łamiemy), ale zostawia ślad: 2502
wejścia w 16 backtestach o RÓŻNYCH parametrach, plus manifest zdradzający
semantykę (`PipFall` = „Pip Fall Below 4H Low", `MinSMC` = „Minimum SMC
Signals"). Odtwarzamy więc regułę z jej skutków, nie z kodu.

Kod: `research/quantlab_research/smc_reverse.py`, testy
`research/tests/test_smc_reverse.py`.

## 1. Sondy przed modelem (hipotezy z manifestu)

**Hipoteza A: `PipFall` to POZIOM pod dołkiem 4H.** Gdyby tak było, rozkład
odległości ceny wejścia od dołka `BarsLookUp` zamkniętych barów 4H musiałby
przesuwać się razem z parametrem między konfiguracjami. Zmierzone (PipFall
−69, −81, −85, −99, +10):

| config | PipFall | mediana dystansu do dołka 4H [ATR] | p10..p90 |
|---|---|---|---|
| 2022t4 | −81 | −1.21 | −1.87 .. 0.11 |
| Test6_25 | −85 | 0.01 | −1.53 .. 2.67 |
| Test4_26 | −85 | 0.85 | −0.95 .. 2.80 |
| Test5_26 | −99 | 1.24 | −0.87 .. 3.20 |
| STH4tick | +10 | 2.13 | 0.00 .. 4.07 |

Rozrzut ~3 ATR i brak przesunięcia z parametrem. **Hipoteza A odrzucona** —
zgodnie z sondą PipFall z 2026-07-22, tu potwierdzona na 7 konfiguracjach
i z normalizacją ATR (poprzednia liczyła w cenie, co przy złocie 1800→4300
myli epoki).

**Hipoteza B: wyzwalaczem jest świeże ekstremum.** Wejścia faktycznie siedzą
przy BIEGNĄCYM ekstremum formującego się bara 4H (mediana 0.0–0.3 ATR,
48–70% bliżej niż 0.25 ATR). Ale **częstość bazowa takiego momentu to ~50%
wszystkich barów M5** — w środku bara 4H cena prawie zawsze jest blisko
któregoś ze swoich biegnących ekstremów. Wyzwalacz sam z siebie nie niesie
informacji; filtr (`MinSMC`) przepuszcza 0.1–2% kandydatów. **Cała selekcja
siedzi w filtrze** — i to jego mierzymy dalej.

## 2. Co ta próba robi inaczej niż `entry_mining.py` (v1)

**Cenzurowana przestrzeń negatywna.** Bot z `MaxOpenPositions=2` nie MÓGŁ
wejść, mając oba sloty zajęte — „brak wejścia" w takim momencie nie jest jego
decyzją „nie". V1 uczyła na wszystkich barach bez wejścia, czyli w dużej
części na zajętości slotów. Tu każdy bar jest etykietowany per konfiguracja,
z jej własnym limitem i jej własnymi oknami pozycji (test regresyjny pilnuje,
że ani jeden zajęty moment nie przecieka do negatywów).

Dodatkowo: 16 konfiguracji naraz (różne progi tej samej reguły → uczy się
kształtu, nie progu) i referencje wyłącznie z barów zamkniętych albo z
biegnących wartości bara formującego się (co bot faktycznie widział).

## 3. Wynik

Siatka M5, negatywy podpróbkowane 1:12, model: gradient boosting (sufit) plus
drzewo głębokości 3 (czytelność). Kontrola negatywna: te same cechy,
przetasowane etykiety treningowe, 5 ziaren.

| podział | AUC reguły | AUC kontroli | lift top-N | lift kontroli (mediana / max) |
|---|---|---|---|---|
| te same konfiguracje, czas (train ≤2026-04, test ≥2026-05) | **0.672** | 0.475 | 2.07× | 0.87 / 1.06 |
| lata: train 2022+2025, test 2026 | **0.660** | 0.494 | 1.85× | 1.29 / 1.38 |

Reguła bije każde ziarno kontroli w obu podziałach — **struktura jest realna,
ale słaba**. AUC 0.66–0.67 to „lepiej niż rzut monetą i tyle"; przy tej
zdolności nie da się wskazać, w którym momencie bot wejdzie.

Uwaga metodologiczna: `lift top-N` jest zawyżony przy skorelowanych wierszach
(ten sam moment rynku występuje raz na konfigurację) — widać to po kontroli,
która w podziale rocznym daje 1.29 zamiast 1.0. **Miarą rozstrzygającą jest
AUC**, lift podajemy pomocniczo.

Najważniejsze cechy (spadek AUC po przetasowaniu): momentum M5 (0.097),
odległość od szczytu ostatniego zamkniętego 4H (0.033), odległości od
biegnących ekstremów (0.025/0.023), reżim zmienności (0.016). Czyli model
łapie głównie **kiedy bot jest aktywny** (zmienność, świeży ruch), nie **co
wybiera**. Cechy „strukturalne" SMC, które próbowaliśmy zakodować (sweep
dołka/szczytu, pozycja premium/discount w dniu), mają wagę ~0.

## 4. Wniosek

Odtworzenie reguły wejścia z cech barowych **nie udało się** i teraz wiemy,
ile dokładnie brakuje: sufit tego podejścia to AUC ≈ 0.67 na nieoglądanym
okresie. To spójne z testem parzystości z 2026-07-21 (przewaga bota siedzi
w WEJŚCIU, a nasze przejrzyste wejście jest statystycznie nieodróżnialne od
losowego przy tej samej geometrii) — i domyka wątek liczbą zamiast wrażenia.

Co z tego zostaje użytecznego:

- **Sondy A i B zamykają dwie hipotezy z manifestu** (poziom PipFall, świeże
  ekstremum jako wyzwalacz) — nie trzeba do nich wracać.
- **Cenzurowanie slotów** to poprawka metodyczna wielokrotnego użytku: każde
  przyszłe uczenie na cudzych transakcjach musi ją mieć, inaczej model uczy
  się limitu pozycji zamiast reguły.
- Kierunek, który NIE został wyczerpany: reguła może operować na strukturze
  nieujętej w tych 15 cechach (sekwencje BOS/FVG/order block liczone
  wieloskalowo, pamięć poziomów z wielu dni). Dociągnięcie tego to uczenie
  reprezentacji na oknach cenowych — czyli dokładnie ta ścieżka, przed którą
  ostrzega werdykt „AI-trener" (DECISIONS.md). Bez nowego źródła sygnału nie
  wracamy.

Rekomendacja bez zmian względem 2026-07-22: wartość dla pieniędzy jest w
**forward-teście demo oryginalnego bota na P_D**, nie w jego klonowaniu.
