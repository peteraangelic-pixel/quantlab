# Decyzje architektoniczne i ocena metod

Stan: 2026-07-16. Ten dokument tłumaczy, co wchodzi do projektu, co później,
a co odrzucamy — i dlaczego. Kolejność ma znaczenie: metody „później" mają
sens dopiero, gdy istnieje baseline i uczciwa walidacja, inaczej nie da się
stwierdzić, czy cokolwiek wnoszą.

**Zanim zaproponujesz nową metodę — przeczytaj „Werdykty empiryczne" na
końcu.** Kilka atrakcyjnych pomysłów zostało już obalonych LICZBAMI na
własnych danych; wracanie do nich bez nowego źródła sygnału to strata czasu.

## Teraz (fundament)

- **Rust do warstwy real-time, Python do badań** — standardowy podział w
  branży; walka z ekosystemem ML w Ruście to strata tygodni.
- **Gradient boosting (LightGBM) jako baseline** — nie dlatego, że jest
  „nowoczesny", tylko dlatego, że jest silnym punktem odniesienia. Każda
  wymyślniejsza metoda musi go pokonać out-of-sample po kosztach, inaczej
  jest szumem.
- **Protokół anty-overfitting od pierwszego dnia** (patrz sekcja niżej).
- **Zapis WSZYSTKIEGO** (ticki, decyzje, wypełnienia) do Parquet — dane to
  jedyny zasób, który rośnie z czasem niezależnie od tego, które podejście
  wygra.

## Później (po baseline, obiecujące)

- **Ewolucja / quality-diversity (CMA-ES, MAP-Elites)** — TAK, ale wyłącznie
  offline w symulatorze, nigdy „500 agentów na żywym demo". Fitness liczony
  na kroczących oknach out-of-sample, selekcja z korektą na wielokrotne
  porównania (deflated Sharpe). MAP-Elites jest tu ciekawszy niż czysty
  algorytm genetyczny: utrzymuje RÓŻNORODNE strategie (osie behawioralne:
  częstotliwość handlu, kierunkowość, czas trzymania), co daje portfel
  niezależnych podejść zamiast jednego przeuczonego zwycięzcy.
- **Symboliczna regresja / genetic programming do odkrywania cech** — to
  jest praktyczna wersja „AI odkrywa zależności, których człowiek by nie
  zaprogramował" (podejście znane z alpha-miningu WorldQuant). Ewoluujemy
  wyrażenia nad operatorami (ts_rank, delay, corr, delta...) na danych
  wielu instrumentów, z brutalną walidacją OOS.
- **Self-supervised / representation learning na tickach** — obiecujące
  (maskowane/kontrastowe pretrenowanie na sekwencjach), ale wymaga miesięcy
  własnych danych tick. Zaczynamy zbierać je od dziś właśnie po to.
- **Online learning / wykrywanie dryfu** — rynek jest niestacjonarny;
  praktyczna forma to okresowy retrening + monitoring dryfu rozkładów cech,
  nie „continual learning" z papierów.
- **RL (PPO/SAC) do zarządzania pozycją** — sensowne wąsko: nie „RL odkrywa
  strategię", lecz „RL uczy się timing wyjścia przy danym sygnale wejścia",
  w symulatorze z pełnym modelem kosztów.

## Odrzucone (z uzasadnieniem)

- **MuZero / Dreamer / world models** — zaprojektowane do środowisk o
  stałych regułach i wysokim signal-to-noise (gry). Rynek: reguły dryfują,
  SNR skrajnie niski, a "model świata" nauczony na historii koduje przeszły
  reżim. Koszt badawczy ogromny, oczekiwany zysk wobec LightGBM+ewolucja —
  nieudowodniony. Wrócimy, jeśli literatura pokaże replikowalne wyniki.
- **NEAT / neuroewolucja topologii** — pożera próbki, a przewaga nad
  CMA-ES na parametrach prostszych modeli nie została wykazana w tradingu.
- **GNN** — graf relacji ~10 instrumentów jest zbyt mały, by GNN miał co
  jeść; korelacje międzyrynkowe załatwia zwykła macierz cech.
- **Neuro-symbolic AI** — jako hasło zbyt mgliste; jego użyteczna część to
  właśnie symboliczna regresja (patrz wyżej).
- **Transformery dla szeregów czasowych jako główny model** — wyniki w
  literaturze finansowej są mieszane; proste baseline'y często wygrywają.
  Dopuszczalne później jako enkoder reprezentacji, nie jako pierwsza broń.
- **Social media jako źródło danych** — szum, spam, boty; koszt czyszczenia
  przewyższa wartość na naszym horyzoncie. Kalendarz makro + nagłówki
  agencyjne wystarczą.
- **LLM w pętli decyzyjnej** — latencja (setki ms+), niedeterminizm, brak
  kalibracji numerycznej. LLM zostaje w warstwie 3: ekstrakcja zdarzeń,
  hipotezy, analiza logów.
- **MCP cTrader jako kanał wykonania** — MCP to warstwa human-in-the-loop
  (wygodna do pytań „jaki mam PnL"), nie strumień o niskiej latencji.
  Wykonanie i dane: wyłącznie Open API (protobuf/TLS).

## FIX obok Open API (2026-07-15)

Aplikacja Open API czeka na zatwierdzenie KYC ("Submitted") i cTrader nie
oferuje mock-tokenów. FIX API działa natychmiast (hasło konta + dane sesji
z cTrader desktop), więc recorder obsługuje oba źródła (`source = "fix" |
"openapi"`). FIX QUOTE wystarcza do ticków bid/ask (+ wolumeny top-of-book,
których Open API w spotach nie daje). Ograniczenia FIX: brak historii,
uboższe metadane symboli; dlatego Open API pozostaje kanałem docelowym
(historia, zlecenia z etykietami), a FIX odblokowuje Etap 0 od dziś.
Sesja TRADE (port 5212) istnieje, ale wykonanie budujemy na Open API.

**Aktualizacja 2026-07-17** (po `crates/trader`, PR #26/#27; przegląd
zewnętrzny w arena/codex.txt): decyzja POTWIERDZONA świadomie — FIX TRADE
= harness integracyjny demo (protokół, rekonsyliacja, testy awarii),
kanoniczny silnik wykonawczy = Open API (KYC zatwierdzone 2026-07-17).
NIE utrzymujemy dwóch równoległych silników do handlu: strategia/bot
powstanie na Open API, FIX TRADE zostaje narzędziem testowym. Demo to
laboratorium WYKONANIA, nie przewagi (fill nierealistyczne — dowód edge'u
wciąż wyłącznie przez walk-forward + DSR na danych).

## Python vs Rust w backteście (2026-07-15)

Zmierzone: silnik Pythona robi ~2.4 mln ticków/s na rdzeniu (pętla to
dict/float, bez ciężkiej pracy). Arena (100 agentów × dzień ticków) mieści
się w sekundach — kryterium "szybciej niż realtime" bite o ~4 rzędy
wielkości, więc port do Rusta NIE jest wąskim gardłem Etapów 1.5–3.
Zasady:
- cechy liczymy WEKTOROWO w polars (w środku Rust, wielordzeniowy) — pętla
  per tick dostaje gotowy wiersz cech i zostaje tania;
- równoległość agentów: multiprocessing (agenci niezależni; GIL bez
  znaczenia między procesami);
- port do Rust (rayon) planowo na Etap 4, gdy ewolucja zażąda 10^4–10^6
  ewaluacji; wersja Pythonowa zostaje wtedy WYKONYWALNĄ SPECYFIKACJĄ —
  port musi dawać identyczne wypełnienia na tych samych danych (testy
  różnicowe), inaczej "zysk" strategii może być bugiem symulatora.

## Format danych (decyzje schematu)

Zapisujemy surowe fakty, NIE pochodne: mid i spread są zawsze wyliczalne
z bid/ask — ich zapis to redundancja i ryzyko niespójności. Zapisujemy za
to: `recv_ts_ms` (zegar lokalny), `event_ts_ms` (zegar brokera → latencja
= różnica), `seq` (numer sekwencyjny źródła → wykrywanie luk), `src`
(fix/openapi), `bid_vol`/`ask_vol` (FIX daje wolumeny top-of-book — cenne
do cech mikrostruktury), a w metadanych każdego pliku Parquet: wersję
recordera i commit git. Rotacja godzinowa, kompresja Snappy.

## Protokół anty-overfitting (obowiązuje każdą metodę)

1. Chronologiczny podział: trening → walidacja krocząca (walk-forward) →
   **święty holdout**, którego nikt nie dotyka do końcowej oceny.
2. Purged cross-validation z embargiem (López de Prado) — bez przecieku
   między foldami przez nakładające się etykiety.
3. Każdy wynik raportowany PO kosztach (spread + prowizja + poślizg model).
4. Korekta na wielokrotne testy: deflated Sharpe ratio; liczymy KAŻDĄ
   przetestowaną wariację, nie tylko zwycięzców.
5. Rejestr eksperymentów: hipoteza przed testem, wynik po — bez wyjątków.
6. Sanity-check: strategia musi przegrywać na danych z przetasowanymi
   zwrotami (jeśli zarabia na szumie — mierzy przeciek, nie edge).

## Dane (docelowy zestaw subskrypcji)

Rdzeń: XAUUSD + EURUSD, USDJPY, US500, NAS100, ropa (XTIUSD), BTCUSD —
wszystko dostępne u Pepperstone przez jedno API, wspólne znaczniki czasu.
DXY/TIPS/rentowności: brak bezpośrednio w cTrader; DXY aproksymujemy
koszykiem par FX, rentowności — osobne źródło (FRED, opóźnione — wystarczy
do cech reżimowych). Kalendarz ekonomiczny: osobny ingest (Etap 3).

## Wybór instrumentu

Nie przesądzamy XAUUSD. Pierwsze badanie na własnych danych (Etap 2):
empiryczny ranking instrumentów po (zmienność / koszt round-trip),
stabilności spreadu i autokorelacjach krótkoterminowych. Decyzję podejmuje
tabela z liczbami, nie przekonanie. Zmienność annualizowana (H1, 2015–2026,
`multi_history.summary()`): BTCUSD 57.7% > XTIUSD 48.9% > NAS100 23.1% >
US500 18.8% > USDJPY 8.9% > EURUSD 8.0%. Brakujący wymiar (koszt RT) —
z własnych nagrań, nie z historii.

---

# Werdykty empiryczne (co JUŻ sprawdziliśmy na własnych danych)

Ta sekcja istnieje, żeby nie testować po raz siódmy tego samego. Każdy wpis
ma liczby i kod. **Nie wracamy do obalonych pomysłów bez NOWEGO ŹRÓDŁA
SYGNAŁU** — żadna optymalizacja nie wyprodukuje informacji, której w danych
nie ma.

## ⛔ „AI/LLM-trener nadzorujący i poprawiający boty" — OBALONE (2026-07-16)

Hipoteza: boty przegrywają, bo są sztywne; nadzorca widzący ich błędy („za
szybko wyszedł") i iteracyjnie wprowadzający poprawki da lepsze wyniki.

Dwa NIEZALEŻNE eksperymenty, różne dane i metody, ta sama sygnatura:

1. `research/quantlab_research/coach.py` + `run_coach_experiment.py` (XAUUSD
   H1 2004–2026, 24 agentów × 3 rundy, walk-forward, trener widzi tylko IS):
   heuristic OOS Sharpe/d **0.035** > brak trenera 0.027 > trener losowy
   0.015 — trener BIJE obie kontrole, **ale DSR = 0.00** po odpokutowaniu
   96 obejrzanych konfiguracji. Poprawa nieodróżnialna od strojenia.
2. `arena/WYNIKI_AI_TRENER.md` (XAUUSD 2022–2026): **„trener idealny"
   (hill-climbing) = matematyczna GÓRNA GRANICA każdego LLM-trenera**
   (żaden model nie poprawi bota lepiej niż wyszukiwanie zawsze wybierające
   najlepszą poprawkę). Wynik: **+$551 TRAIN → −$2200 OOS**, czyli **4×
   gorzej** niż trener prostszy (−$553). Im lepsza optymalizacja przeszłości,
   tym doskonalsze przeuczenie. **Na czystym szumie trener „poprawił" boty
   NAJLEPIEJ ze wszystkich (+$632)** — mimo że nie ma się tam czego nauczyć.

**Wniosek:** rosnąca krzywa poprawek NIE jest dowodem uczenia się rynku.
Problem nie leży w sztywności botów ani w inteligencji nadzorcy — na tym
horyzoncie w danych nie ma sygnału, a im sprawniej system „się uczy", tym
szybciej zapamiętuje szum. LLM robiłby tę samą pętlę, tylko wolniej,
niedeterministycznie i z halucynacjami.

## ⛔ Ranking areny / best-of-N jako selekcja — OBALONE

150 tys. losowych agentów: korelacja rang IS↔OOS **+0.047 ≈ 0**; top-20
z 5000 na 22 latach OOS: 16/20 na minusie, mediana −89k USD. Najlepszy
z 150k (+11k) ledwo bije najlepszego z 5k (+10.8k) — saturacja √ln N, czysta
statystyka ekstremów. `run_dsr_demo.py` pokazuje to ilościowo: surowy Sharpe
najlepszego rośnie z N (0.16 → 0.29), próg SR* rośnie razem z nim, DSR
zostaje ~0.5. **Selekcja wyłącznie przez walk-forward + deflated Sharpe.**

## ⛔ System nagród / RL-owa selekcja agentów — OBALONE wprost (2026-07-18)

Pomysł „konkurujący agenci nagradzani za zysk" przetestowany dosłownie
(`reward_training.py`, hipoteza ex ante): populacja 40 trend_followerów,
nagroda = net PnL, top-10 przeżywa i mutuje, 12 pokoleń, budżet 480
ewaluacji, 60% ticków XAUUSD trening / 40% OOS z embargiem.

- TRENING: ewolucja +12 492 USD — 3× lepiej niż ślepe losowe szukanie
  z tym samym budżetem (+4 059). System nagród „działa".
- OOS: czempion ewolucji **−5 935 USD** — GORSZY nawet od czempiona
  ślepego szukania (−5 168). Pełna inwersja.
- Kontrola negatywna: na syntetycznym szumie bez sygnału (przetasowane
  przyrosty mid) ewolucja „poprawiła się" JESZCZE BARDZIEJ (+14 406,
  ratio 1.25 vs dane realne) — mechanizm nagród równie entuzjastycznie
  uczy się tam, gdzie z definicji nie ma czego.

Ta sama sygnatura co „AI-trener" i „best-of-N" (wyżej): im mocniej
optymalizujesz przeszłość, tym doskonalsze przeuczenie. **Krzywa nagrody
NIE jest dowodem uczenia się rynku — bez nowego źródła sygnału każdy
system nagród na tych danych wyłania mistrzów zapamiętywania szumu.**

## ⛔ LLM jako decydent handlowy NA ŻYWO — BRAK przewagi (2026-07-18)

Autoryzowany przez użytkownika wyjątek od zasady „LLM nie decyduje":
7 lokalnych modeli (270M–27B, LM Studio) grało po ~25 min na żywo na
koncie demo (koszyk 6 krypto, do 20 pozycji, kontrole losowe lustrzane
1:1 wg liczby akcji). Wynik (`runner llm`, wpisy `llm_arena_*` w
experiments.jsonl): **żaden model nie zarobił po kosztach**; jedyny
nieujemny wynik (+0.02) miał model, który przez timeouty wykonał
1 transakcję. Strata skaluje się z INTENSYWNOŚCIĄ handlu (54 trx → −78;
2 trx → −0.76), nie z rozmiarem modelu. Ciekawostka: modele 4B biły
własne kontrole losowe, bo częściej wybierały najtańszy symbol (BTCUSD
2.4 bp vs SOL/XRP ~50 bp) — **rozumieją koszty, nie przewidują kierunku**.
Modele „myślące" ≥9B na 8 GB VRAM nie mieszczą się w 180 s/decyzję.
Zasada „LLM raportuje, nie decyduje" wraca w mocy; ewentualny powrót
tylko z nowym źródłem sygnału (jak każdy wpis w tej sekcji).

## ⛔ Selekcja walk-forward trend_followerów na własnych tickach — BRAK sygnału (2026-07-18)

Formalny werdykt Etapu 2 (`run_stage2_verdict.py`, kryteria ex ante w
experiments.jsonl): 400 losowych „osobowości" trend_followera, 80 h ticków
XAUUSD, okresy 30 min, harness reselection (IS 60 / OOS 20 / embargo 2 /
top-20). Wynik: **DSR 7.7e-11** (próg 0.95), wszystkie Sharpe OOS ujemne
(selekcja −0.28, kontrola losowa −0.35, wszystkie −0.56).

**Wniosek metodologiczny ważniejszy niż sam werdykt:** kontrola negatywna
(wspólna permutacja wierszy macierzy zwrotów) dała **tę samą** korelację
rang IS↔OOS (0.60 vs 0.58) i tę samą „przewagę" selekcji nad losową.
Czyli wysoka corr rang i `selected_beats_random` mierzą tu **trwałą
strukturę przekrojową kosztów** (strategie mniej aktywne tracą mniej —
zawsze, w każdym przetasowaniu czasu), a nie powtarzalność sygnału.
**Corr rang i „selekcja > losowa" nie są samodzielnym dowodem sygnału —
każdy przyszły werdykt selekcji musi mieć kontrolę permutacyjną, a
kryterium rozstrzygającym jest DSR.**

## ⛔ Rodzina B/B3 (Q-learning na sygnałach międzyrynkowych) — OBALONA po kanonie (2026-07-18)

Seria eksperymentów 10–14 z `arena/` + zewnętrzne laboratorium użytkownika
(`Documents/sqlite super/b3-research-lab`): agenci Q-learning ślepi na kurs
celu (stan = okno makro 12–15 UTC × znaki momentum 24h trzech innych
rynków), softmax w treningu, protokół ligowy. Port kanoniczny:
`research/quantlab_research/b3.py` (kotwice replikacji co do centa;
b3_lab.py użytkownika miał dla BTC inną kolejność bitów stanu — mediana
się zgadza dopiero po odtworzeniu kolejności z `b3_full_battery.py`).

Jedyna „żywa" komórka rodziny (B3 na BTCUSD, mediana +4753 netto przy
always-long −3808) przeszła PREREJESTROWANY kanon: 16 seedów × 4 okna ×
benchmarki {AL, always-short, flat, pasywne vol-AL} + DSR (n_trials=64)
+ wrażliwość kosztowa. **Wynik: OBLANA (3 z 4 kryteriów)**:

- okna final_q3/final_q4: mediana −657 / **0 transakcji** — w bessie
  2025-26 (always-short +47.9k) wytrenowane B3 stoi z boku; mechanizm
  nie łapie NIC z ruchu, który rzekomo „taimował";
- DSR 0.434 w najlepszym oknie (< 0.5) — nieodróżnialne od ekstremum
  rodziny ~50 komórek; przy koszcie 40 USD/RT zysk bazowy spada
  z +5491 do +2333, przy 60 znika;
- w KAŻDYM oknie istnieje pasywna strategia ≥ B3. To beta reżimu
  treningowego (short/flat z bessy 2022), nie timing.

Ulepszenia z planu labu przetestowane jako osobne ramiona (strict
walk-forward, λ tylko z walidacji, predykcje ex ante — potwierdzone 3/3):
**hybryda przegrywa z własnym pasywnym cieniem** (vol-AL binarny costed
+985/+696 vs hybryda +506/+448 na obu foldach XAUUSD) — decyzje Q
POGARSZAJĄ czysty vol-targeting; B3-C (koszt w nagrodzie) tnie obrót,
ale nie bije benchmarków, a wybór λ na walidacji jest niestabilny.
**Cała historyczna „przewaga" hybrydy to pasywny sizing zmienności —
znana technika, która nie potrzebuje RL, lig ani sygnałów.** Raporty:
`research/reports/b3/`, wpisy `b3_*` w experiments.jsonl.

Dogrywka na życzenie użytkownika („przetestuj B na 10 latach"): kanon
powtórzony na najdłuższej osi osiągalnej z kanonicznym stanem (2018–2026,
42 545 barów; sygnał BTC ogranicza początek). **XAUUSD: mediana netto
ujemna we WSZYSTKICH 4 oknach** (DSR ≤ 0.143) — „88% AL" z eksp. 13 było
artefaktem okna 2024+. **BTCUSD: komórka znika całkowicie** — trening na
2018–2020 nie formuje polityki short i B3 gra 0 transakcji w 3/4 okien;
jedyne dodatnie okno to 13% ruchu always-long w hossie (beta). Dłuższy
horyzont nie ujawnił przewagi — zdemaskował betę do końca.

Dogrywka „amnezyjna" (pomysł usera 2026-07-19: zero treningu, pamięć
tylko 60–120 min na M1, fazy tłumu impuls→wyhamowanie→wahanie→
rozstrzygnięcie + fałszywe odbicie): **OBLANE, 0 kandydatów** na 6
symbolach × 2,5 roku M1 (~5,9 mln barów, `amnesia.py`, raport
`research/reports/amnesia/`). Online-Q bez pretreningu = generator
obrotu (do −1,8 mln USD na BTC); maszyna faz ujemna; wariant
„fałszywe odbicie" jako jedyny dodatni i kosztoodporny na NAS100
(+755/+425, przeżywa 2× koszt), ale nie bije always-long (beta hossy).
Wniosek: amnezja usuwa betę reżimu, lecz nie zostawia sygnału — okno
1–2 h na M1 nie niesie informacji pokrywającej spread CFD; jeśli
wracać, to tylko selektywny fakeout × maska metronomu zmienności.

## ⛔ Intraday M1/M5/M15 po kosztach — ZAMKNIĘTE (Etap 2, 2026-07-19)

Nowa baza barów z Open API (`backfill --period`): M1 2024+, M5/M15 od
2013 (~12 mln barów, 6 symboli; XTIUSD nie istnieje intraday na demo).
Trzy prerejestrowane testy (`research/reports/etap2_intraday/`):
(1) **LGBM walk-forward** — IC dodatnie u 6/6 na M5 (do +0.018,
najmocniejsza struktura w historii projektu), ale progi stabilności
padają i WSZYSTKIE strategie decylowe netto ujemne; (2) **metronom
jako kierunek** (kontynuacja/fade pierwszych 15 min okna) — ujemny;
dodatni fade BTC z M1 2024–26 OBLAŁ prerejestrowaną konfirmację na
nieoglądanej osi M5 2018–2023 (−32k/−2.7k) — artefakt reżimu, lekcja:
dodatni wynik na ramieniu KONTROLNYM wymaga konfirmacji na świeżej osi;
(3) **fakeout × maska metronomu** — maska tnie straty ~2×, BTC M5
+3.2k/+2.2k w obu połowach, ale AL +10.6k/+10.8k. **Sygnał intraday
istnieje i jest rząd wielkości poniżej spreadu CFD — timing/selekcja
redukują szkody, nie tworzą przewagi. Nie wracać do kierunkowych
strategii intraday na CFD bez zmiany struktury kosztów (inny broker/
klasa konta/instrument) albo nowego źródła sygnału.**

## ⛔ Makro jako sygnał PROGNOSTYCZNY — OBALONE (`crossmarket.py`)

Złoto vs FRED (2004–2026, ~5600 dni): korelacje **WSPÓŁBIEŻNE** silne i
zgodne z teorią (DXY −0.33, TIPS 10Y −0.24, 2Y/10Y ~−0.19, breakeven +0.06),
ale **lead-lag przy lag ≥ 1 ≈ 0** (0.02–0.05) i **zmienia znak** między
reżimem pre- i post-2022. Granger: kilka niskich p (VIX→złoto 0.002), ale
przy 30 testach to szum wielokrotnych porównań. **Makro = cechy reżimowe/
kontekstowe, nie sygnały prognostyczne.**

## ✅ Kalendarz makro jako METRONOM ZMIENNOŚCI — POTWIERDZONE, najmocniejsze

`arena/WYNIKI_OKNA_RUCHOW.md` (Eksp. 7, 7 symboli, H1, ostatni rok). Duży
ruch = |log-ret H1| > 4× rolling σ(168h). Okno makro USA **12–15 UTC**
(baza losowa 16.7%) skupia duże ruchy **2–3× ponad losowość u WSZYSTKICH
7 symboli**: NASDAQ 55.7%, EURUSD 45.8%, XAUUSD 44.2%, SP500 42.9%,
BTCUSD 40.3%, USDJPY 34.9%, WTI 30.4%.

Każdy rynek ma też WŁASNY drugi metronom: jen 07:00 UTC (Tokio/BoJ), ropa
niedzielne otwarcie 22:00 (8/10 ruchów w niedzielę — OPEC+ decyduje
w weekendy), BTC 01:00–02:00 (Azja). BTC mimo rynku 24/7 ma tylko 10/67
dużych ruchów w weekend — era ETF zsynchronizowała krypto z kalendarzem USA.

**„Czas zmienności jest przewidywalny, kierunek NIE."** To jedyna
niepodważalna regularność całej serii i wszystkie te okna to KALENDARZE
(czas znany ex ante), nie sygnały kierunkowe. Zastosowania: (a) forced-flat
/ kary eventowe per instrument wg jego własnych okien; (b) blackout-maski
i model kosztów zależny od okna (spread w oknach eksploduje) — spina się
z `events.py:blackout_mask`; (c) research post-event driftu per rynek.

## ✅⛔ Sekundowy lead-lag międzysymbolowy — ISTNIEJE, ale spread go zjada (2026-07-18)

Pomysł użytkownika („sygnały wyprzedzające o sekundy") przetestowany na
własnych nagraniach tickowych (`ticklag.py`, 338k sekund, 14–18.07,
prerejestrowany protokół z kontrolą przesunięć cyklicznych i korektą na
270 komórek). **Potwierdzone statystycznie i stabilne między połowami
próbki**: indeksy USA prowadzą BTC i złoto o ~1 s (NAS100→BTCUSD corr
+0.123, z=+47; US500→XAUUSD +0.066, z=+29), dolar/jen działa na złoto
ujemnie (USDJPY→XAUUSD −0.041); efekt gaśnie przy 30 s. To DRUGA
potwierdzona regularność projektu (po metronomie zmienności).

**ALE po pełnym medianowym spreadzie każda istotna komórka jest ujemna**:
brutto najlepszej (+1.46 USD/trade na BTC) to ~1/10 spreadu (15 USD);
nawet przy połowie kosztu ujemne. Ta marża należy do HFT z egzekucją
sub-spreadową — przez CFD retail jest niedostępna. Zastrzeżenie: wspólna
agregacja feedu brokera może zawyżać „wyprzedzenie". Użyteczność dalej:
(a) kandydat na CECHY do modeli o etykietach sekundowych (Etap 2),
(b) twardy argument, że na tym rachunku przewagi trzeba szukać na
horyzontach, gdzie sygnał > spread, nie w mikrostrukturze.

## ✅ LLM w warstwie 3 (offline) — DOZWOLONE i zbudowane

`textfeatures.py`: komunikaty FOMC/CPI → `stance`/`surprise`/`uncertainty`,
offline, PRZED walidacją. Twarda kontrola bazowa: `KeywordExtractor`
(deterministyczny słownik), którą LLM musi pobić OOS, żeby uzasadnić koszt.
`LLMExtractor` wymusza JSON, przycina zakresy, na złą odpowiedź zwraca None
(zero cichych zmyśleń). Backend: endpoint OpenAI-compatible (LM Studio/
Ollama; `coach.openai_compat_client`). **LLM nigdy nie dotyka decyzji.**

**Granica doprecyzowana 2026-07-17** (przegląd arena/codex.txt): LLM nie
generuje `buy/sell/wait` NAWET jako „obserwator" — jego rola to streszczanie
stanu, klasyfikacja tekstu, opis anomalii i raport po sesji. Decyzje
handlowe: wyłącznie deterministyczny kod za twardą bramką ryzyka
(`crates/trader`: allowlista, limity, kill-switch, audyt, rekonsyliacja).
Zmierzone latencje lokalnych LLM (8 GB VRAM): gemma-4-e4b ~15–29 s/decyzję,
qwen3.5-9b ~15–54 s (myślenia nie da się wyłączyć promptem) — fizycznie
poza pętlą wykonawczą. Nuans do werdyktu FOMC: „brak dowodu dla tej
konfiguracji (model/prompt/32 zdarzenia)", nie „tekst nie może dać sygnału";
przy powrocie do tematu logować per zdarzenie surową odpowiedź modelu,
wersję/quant, prompt i parametry (reprodukowalność).

## Zegar i jakość feedu (2026-07-16)

- RTC maszyny dryfuje **~90 ms/h (−2.15 s/dobę)** liniowo. Jednorazowy
  resync NIE wystarcza. Naprawione trwale: `ops/enable-time-sync.ps1`
  (w32time Automatic, poll 900 s) → offset ~14 ms. `recv_ts − event_ts`
  w danych sprzed 2026-07-16 odzwierciedla dryf, nie latencję.
- **XTIUSD** (id 99) na demo FIX: 1 snapshot i cisza — feed nie streamuje
  tego wariantu ropy; to wybór symbolu, nie bug (procedura swapu:
  `ops/README.md` §4). Historia WTI jest OK (Dukascopy `lightcmdusd`).
- **EURUSD** na demo: ~70% ticków bid==ask — natywna 5-cyfrowa skala
  cTradera (PRICE_SCALE=1e5, bez utraty precyzji), syntetyczny pricing demo.
  **Nie licz kosztów EURUSD z surowego spreadu tego feedu.**
- Feed wysyła pełny top-of-book w każdej wiadomości (0% wierszy
  jednostronnych u 6 płynących symboli) → recorder nie potrzebuje książki.
- **Spread demo NIE nadaje się do kalibracji kosztów eventowych**
  (2026-07-16, `vol_windows` na ~2 dniach ticków): w oknach zmienności
  spread jest NIŻSZY niż poza nimi (ratio 0.42–1.00) — syntetyczny pricing
  rozszerza spread nocą (płynność), nie przy publikacjach; tempo ticków
  w oknach rośnie (1.2–1.5×). Okna z Eksp. 7 pozostają kalendarzem
  ZMIENNOŚCI (zweryfikowane na realnych H1); model kosztów per okno —
  z profilu godzinowego (`vol_windows.spread_profile`), rekalibracja
  dopiero na koncie realnym.
