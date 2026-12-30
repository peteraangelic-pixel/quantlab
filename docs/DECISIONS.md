# Decyzje architektoniczne i ocena metod

Stan: 2026-07-16, **aktualizacja 2026-07-21**. Ten dokument tłumaczy, co
wchodzi do projektu, co później, a co odrzucamy — i dlaczego. Kolejność ma
znaczenie: metody „później" mają sens dopiero, gdy istnieje baseline i uczciwa
walidacja, inaczej nie da się stwierdzić, czy cokolwiek wnoszą.

**Dwa tory projektu (2026-07-21).** Projekt ma dziś DWA równoległe tory i to
rozróżnienie jest ważne, żeby jeden nie ograniczał drugiego:
1. **Platforma badawcza ML** (pierwotny trzon: Rust real-time + Python badania
   + LightGBM baseline + ewolucja/QD). Sekcje „Teraz/Później/Odrzucone" i
   większość „Werdyktów" dotyczą TEGO toru — to długoterminowy kręgosłup.
2. **Boty wykonawcze na cTrader** (bieżący fokus od 2026-07-19: audyt cudzych
   cBotów Maya/Inca/Smart_Trade + budowa własnego, przejrzystego bota
   `breakout_lab`). To tor OTWARTY, z własnym rejestrem eksperymentów.
   Werdykty ⛔ poniżej są ZAWĘŻONE do swoich mechanizmów (grid, AI-trener,
   best-of-N…) i **nie są zakazem pracy nad botem wybicie+trailing.**

**Zanim zaproponujesz nową metodę — przeczytaj „Werdykty empiryczne" na
końcu.** Kilka atrakcyjnych pomysłów zostało już obalonych LICZBAMI na
własnych danych; wracanie do nich bez nowego źródła sygnału to strata czasu.
To nie pesymizm — to oszczędność: protokół anty-overfitting jest NARZĘDZIEM
do znalezienia prawdziwej przewagi (to on złapał iluzję gridu), nie blokadą.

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

**Zakres werdyktów (2026-07-21).** Każde ⛔ jest zawężone do KONKRETNEGO
mechanizmu przetestowanego z liczbami — NIE jest twierdzeniem „żaden bot na
cTrader nie może zarabiać". Otwarty pozostaje tor botów wybicie+trailing na
uczciwych tikach (`breakout_lab`, wpisy `*-breakout-lab` w experiments.jsonl).
Wspólny mianownik wszystkich ⛔ jest jednak żelazny i obowiązuje też ten tor:
**krzywa zysku z optymalizacji przeszłości NIE jest dowodem przewagi; dowód
= walk-forward/OOS + DSR + kontrola na szumie, PO kosztach.**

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

## ⛔ Grid „żniwa zakresu" na tikach demo (kanon Arena.ai) — OBALONE (2026-07-19)

Hipoteza (spec `cboty/SPEC_GRID_KANON_CLAUDE_CODE.md`, prerejestrowana): grid
intraday XAUUSD 07–21 UTC (flat na noc) zbiera „nadmiarowy zakres knotów"
(median(range)/median(|Δclose|) ≈ 2,2–2,5 vs ~2,0 losowe — własność REALNA,
potwierdzona na 2 feedach) i ma dodatnią EV po kosztach na tikach bid+ask.

Kanon (`research/quantlab_research/grid_canon/`): fill buy-limitu ⇔ ask ≤
limit, TP long po bid, margin-gate 1:30/50%, komisja $0.07/oz RT, warianty
zamrożone ex ante, 69M tików z eksportu cTrader (zwalidowanego vs recorder
co do 0.000 na bidach). Wyniki pełnych okien (konto 10k, stała skala):

- **2025**: W1 (replika Maya) **−11 006**, W2 −7 381, W3 −7 512 — wszystkie
  ujemne, gdy AL-intraday +43 300. Margin blokował 30–40% filli (predykcja
  PE Areny ✓). **Kontrola GBM: W1 na czystym szumie +24 419 (mediana)** —
  grid zarabia na szumie WIĘCEJ niż na realnym złocie; trend zabija siatkę.
- **2026 (do 17.07)**: W1 +6 744 — ale mediana GBM +5 604, wynik
  nieodróżnialny od konstrukcji na szumie; W2/W3 ujemne; benchmark
  AS-intraday +47 967 bije wszystko.
- Stressy (poślizg +0.30, koszty ×2) nie zmieniają znaków.

Wszystkie 3 warianty oblewają prerejestrowane kryteria 1–5 na obu pełnych
oknach. Sedno: zyski gridów z backtestów barowych to fill po BIDZIE i luki
syntetycznych ticków; po uczciwym ask-fillu „żniwa zakresu" nie pokrywają
kosztów. Spójne z werdyktem lead-lag („spread go zjada") i audytem cBotów
Maya/Inca (`gridbots.py`: tryby optimistic/realistic/strict — delta = skala
iluzji). Zastrzeżenie: spread demo ≠ live; ale skoro na TAŃSZYM spreadzie
demo nie działa, na żywo nie zadziała tym bardziej. Nie wracać bez nowego
źródła sygnału.

## 🟡 Smart_Trade_H4 (SmartBuyOn4HBreak, cudzy) — jedyny, który przeszedł uczciwy REPLAY (2026-07-19)

Pierwszy audytowany cBot, którego wyniki NIE rozpadły się przy uczciwej
egzekucji tikowej. Replaye zgodne z raportem cTrader co do ~0,1% w oknach
2021 (+35%, 1 strata), IV–XII 2025 (+449%), 2026 H1 (+465%). To odróżnia go
od Maya/Inca (artefakt barów M1) i gridu (obalony). **Ale to NIE jest werdykt
„działa" — to znaczy tylko, że mój model egzekucji zgadza się z cTraderem.**
Otwarte ryzyka, które trzymają to na 🟡, nie ✅:

- ~~„Zwroty są in-sample"~~ — **BŁĄD SPROSTOWANY 2026-07-21.** Optymalizacja
  szła na oknie **I–VII 2026**, więc backtesty na **2025 i 2021 są
  OUT-OF-SAMPLE** względem strojenia. Wcześniejszy zapis (jakoby sety Best
  strojono na IV–XII 2025) był mój błąd i zaniżył ocenę tego bota.
  Ryzyko 40–55% na trade występuje tylko w części setów (Best1/Best2);
  najlepszy zestaw P_D ma 17,7%.
- **Wejście zaszyfrowane** (DRM): rozpracowane są tylko WYJŚCIA (breakeven
  ~$50/$40, trailing ~$25, SL $200) i sizing frakcją ryzyka + guardy
  (DailyProfitTarget, MaxDrawdown, TrailingEquityStop). Regułą wejścia
  (PipFall/MinSMC/BarsLookUp = wybicie ze strukturą SMC) nie widziałem —
  ~10 hipotez behawioralnych odrzuconych.
- **Bez forward-testu**: replay historyczny ≠ przyszłość; spread demo ≠ live.

### Weryfikacja serii Test1–Test6 (2026-07-21) — mocna

Użytkownik dostarczył 6 backtestów **na `tickDataFromServer`** (nie barach M1),
dźwignia 30. Niezależny replay wszystkich transakcji na NASZYCH tikach
(`scratchpad/replay_test.py`, `compare_tests.py`): **maksymalna odchyłka ceny
wejścia i wyjścia = 0.000 USD/oz we wszystkich 6 testach** (kupno po ASK,
sprzedaż po BID), a odtworzony PnL zgadza się z raportem co do naliczonej
komisji. To NIE są artefakty backtestu.

| zestaw | okno | ROI | max DD | najgorsza trx | max MAE/stop |
|---|---|---|---|---|---|
| **P_D** (Test4) | I–VII 2026 (in-sample) | +24 399% | −8,8% | −310 | 0,39 |
| **P_D** (Test6) | **cały 2025 (OOS)** | **+2 631%** | −9,0% | **+9** | 0,40 |
| P_A (Test5, m5) | 2026 | +7 780% | −13,0% | −3 656 | 0,19 |
| P_B (Test2) | 2026 | +42 126% | −10,4% | −13 317 | 0,38 |
| P_C (Test3) | 2026 | +37 646% | −11,9% | −35 196 | 0,29 |

**Bot jest DWUKIERUNKOWY** (2025: 67L/43S; 2026: 178L/**192S**) — dlatego
przeżył krachy 2026 (−12% w III i VI). Geometria ryzyka rozszyfrowana z 1481
modyfikacji SL: stop startowy **$292,35**, po zysku **$49,7** (long) / **$39,9**
(short) SL skacze na `peak ∓ 34,29` i dalej trailuje w **stałym dystansie
$34,29**. Czyli: bardzo szeroki stop na start, ciasny zamek po potwierdzeniu.
Przez **480 transakcji na 2 latach MAE nigdy nie przekroczyło 40% dystansu do
stopa** (max $116 z $292), a najgorsze chwilowe obsunięcie na pozycji to 5–6%
kapitału mimo ryzyka nominalnego 17,7%.

**Rekomendowany zestaw: P_D** (PipFall −85, MinSMC 3, SL 2923.5, Risk 17,7%,
MaxOpen 2, BuyBE 497, SellBE 399, TrailingSL 31, MaxDD 24, TES 49, DPT 922) —
najlepszy OOS, najniższy DD z okna 2026, najlepszy ogon; na tym samym oknie
(IV–XII 2025) bije P_A trzykrotnie. P_B/P_C kupują wyższy zwrot realnymi
stratami jednostkowymi (−13k/−35k).

**Co dalej NIEROZSTRZYGNIĘTE (dlaczego wciąż 🟡, nie ✅):** (a) tylko 2 lata
(2025–2026), obie korzystne — brak walidacji 2021–2024 na tikach (nie mamy
tych tików; wymaga backtestów użytkownika); (b) pełny stop nigdy nie został
trafiony — ogon (luka weekendowa/czarny łabędź > $292 przy do 6 pozycjach)
nie został **spróbkowany**, nie „nie istnieje"; (c) składanie do +2631%/rok
nie jest realizowalne live (cap MaxVolume, płynność, limity brokera);
(d) spread demo ≠ live; (e) brak forward-testu.

**Wniosek:** to najsilniejszy kandydat w projekcie. Zanim realne pieniądze:
walidacja 2021–2024 + forward-test demo ≥4 tyg. Skala ryzyka do decyzji
użytkownika, ale 17,7%/trade przy nietrafionym ogonie to świadomy zakład.

### ⭐ Test parzystości (2026-07-21): przewagą jest WEJŚCIE, nie geometria wyjść

Rozstrzygający eksperyment: nasze przejrzyste wejście (Donchian 20) + **dokładnie
ta sama geometria ryzyka P_D** (sl_abs 292.35, BE 49.7/39.9, trailing 34.29 po
progu BE, risk 17,7%, multi-day, bez filtra sesji), na tych samych tikach:

| wejście | 2025 | 2026 | win rate |
|---|---|---|---|
| Donchian h1 | −54,0% | −18,6% | 83–85% |
| Donchian h4 | +34,0% | −24,5% | 86–90% |
| Donchian m15 | −10,1% | +30,3% | 87–88% |
| **Smart_Trade (P_D)** | **+2 631%** | **+24 399%** | **99,7–100%** |

Różnica dwóch rzędów wielkości przy IDENTYCZNYCH wyjściach. Kluczowa liczba:
dla wejścia losowego geometria daje P(+49,7 przed −292) ≈ **85,5%** — nasze
wejście trafia 83–89%, czyli jest **statystycznie nieodróżnialne od losowego**
względem tej struktury. Bot osiąga ~100%. Przy 85% trafień średnia wygrana
musiałaby przekroczyć ~$51,5/oz żeby wyjść na zero; trailing tyle nie daje.

**Werdykt metodologiczny:** geometria „szeroki stop + ciasny trailing po BE"
POTĘŻNIE wzmacnia przewagę, ale jej NIE TWORZY — bez sygnału wejścia jest
loterią o ujemnej wartości oczekiwanej. Odwrotność częstego mitu, że „liczy
się tylko zarządzanie pozycją". **Nie da się zbudować równoważnika tego bota
bez odtworzenia reguły wejścia** (zaszyfrowanej — nie łamiemy). Konsekwencja
dla `breakout_lab`: nie jest i nie będzie substytutem; jego wartość to silnik
weryfikacyjny, nie produkt.

**Dlaczego wysoki win rate NIE jest dowodem geniuszu:** stop $292,35 przy cenie
4007 = 7,3% ruchu rynku, typowy zysk $56,9/oz = 1,42%. Bot ryzykuje 7,3% by
ugrać 1,4% (1:0,2) → próg opłacalności `p·1,42 = (1−p)·7,3` daje **p = 83,7%**.
Losowe/momentum wejście osiąga 83–89% (stąd nasze ±30%), bot ~100%. Cała
przewaga to **~16 pkt proc. ponad próg** — wąska statystycznie, ogromna w
wyniku przy 17,7% ryzyka i składaniu. Dźwignia maskuje geometrię: „46,9%
zwrotu z marginu" to w istocie 1,4% ruchu złota.

### Laboratorium wyjść (2026-07-21): co poprawia, a co psuje

Symulacja alternatywnych reguł wyjścia na PRAWDZIWYCH wejściach bota
(`research/quantlab_research/exit_lab.py`, `cycling_lab.py`). Walidacja
baseline: odtworzona reguła daje 89,7% (2025) / 80,2% (2026) wyniku bota —
brakujące 10–20% to najpewniej `DailyProfitTarget` (22/110 wyjść to ręczne
domknięcia). Warianty porównywane do tego baseline'u.

| zmiana | 2025 | 2026 | wniosek |
|---|---|---|---|
| BuyBreakeven 200 pips | 55,9% | 67,8% | ⛔ psuje mocno |
| BuyBreakeven 300 | 70,3% | 80,5% | ⛔ psuje |
| BuyBreakeven 400 | 93,0% | 92,8% | ⛔ psuje lekko |
| **BuyBreakeven 497 (autor)** | **100%** | **100%** | ✅ dobrze dobrane |
| zamknięcie połowy @ +$20–40/oz | 67–84% | 73–93% | ⛔ psuje |
| **trailing → $15 po +$100/oz** | **102,3%** | **102,0%** | 🟡 +2%, spójne |
| **cyklowanie @ +10–30% marginu** | **96–99%** | **96–99%** | ✅ neutralne |

**ZASADA SPINAJĄCA (najważniejszy wniosek praktyczny):** nie liczy się KIEDY
realizujesz zysk, tylko **CZY pozostajesz w rynku po właściwej stronie**.
Cyklowanie (zamknij + NATYCHMIAST wróć) zachowuje 96–99%, bo ekspozycja
zostaje — różnica to czyste koszty (~$0,43/oz na obrót). Niższy BE albo
częściowe zamknięcie (zamknij i NIE wracaj) kosztuje 7–44%, bo ekspozycja
znika. To ta sama moneta z dwóch stron i jest spójne z testem parzystości:
przewaga = wejście (kierunek + moment), reszta = utrzymanie ekspozycji.

**Praktycznie:** NIE obniżać BuyBreakeven na żywym koncie. „Szybki bot"
(kilka–kilkanaście transakcji dziennie) budować przez CYKLOWANIE tych samych
wejść — w danych daje to 670 zrealizowanych transakcji w 2025 (2,7/dzień)
i 1946 w 2026 (7,8/dzień) przy 96–97% zysku. Blokada jest techniczna:
zamknięcie pozycji z zewnątrz wyrywa ją spod zarządzania zaszyfrowanego bota.

### Weryfikacja 2022 + próba odtworzenia REGUŁY WEJŚCIA (2026-07-21)

**2022 = test kwasowy zdany.** Cykl podwyżek Fed, złoto w konsolidacji —
reżim niepodobny do hossy 2025–26. Replay na własnych tikach: **odchyłka cen
0.0000**, wyniki realne. test1 +300,2%, test4 +243,5%, **100% trafień**
(26/26 i 22/22), 22–26 transakcji na rok. Teza „to zakład na hossę"
NIEPOTWIERDZONA. **Ale ostrzeżenie:** te konfiguracje (`MaxOpen` 5/3, risk
40,6/34,1%) miały **ekspozycję kierunkową 113–136% equity** i DD −25/−42,7%
— przy trafieniu stopów konto zeszłoby poniżej zera. P_D (risk 17,7%,
`MaxOpen` 2) daje ~35–38%, jak w 2025/26. **Do realnych pieniędzy: P_D.**

**Manifest zdradza semantykę** (`nowyCbot.algo`, gzip po 9-bajtowym nagłówku):
`PipFall` = „Pip Fall Below 4H Low", `MinSMC` = „Minimum SMC Signals",
`TrailingSL` = **procent** (SL = `entry + 0,31×BuyBreakeven`, dystans
trailingu = `BE×(1−31%)` = 34,29 — zgodne z pomiarem), `DailyProfitTarget`
też w %. **Brak deklaracji `AccessRights` → bot nie ma dostępu do sieci**;
plus backtesty deterministyczne offline → reguła jest lokalna, nie zdalna.

**Odtworzenie wejścia — CZĘŚCIOWY sukces.** Analiza separacji cech (994
wejścia vs 5547 losowych, 6 backtestów) dała: **SELL** gdy `pos_h4` ≈ 0,71
(premium) i poprzedni dzień spadkowy (`ret_d1` −78 bps vs +7 losowo);
**BUY** w strefie discount przy podwyższonym ATR. To klasyczne SMC
premium/discount. Podstawione jako wejście do geometrii P_D:

| wejście | 2025/2026 (in-sample) | 2023/2024 (CZYSTY holdout) | win rate |
|---|---|---|---|
| Donchian | ±30% | — | 83–89% |
| **SMC premium/discount** | +98…+1788% | **+26…+55%** | 73–93% |
| bot (P_D) | +2631/+24399% | (2022: +243–300%) | ~100% |

### 🚨 2023–2025: OGON SIĘ SPRÓBKOWAŁ — o wszystkim decyduje SIZING (2026-07-22)

9 konfiguracji, okno 01.01.2023–01.01.2025, `tickDataFromServer`, wszystkie
zweryfikowane replayem (odchyłka **0.0000**). **Pierwsze UJEMNE wyniki bota.**

| Risk / MaxOpen | ROI | win rate | max DD | **max ekspozycja** | zwrot/ekspozycję |
|---|---|---|---|---|---|
| 25,0 / 5 | +398,5% | 100% | −22,3% | 113,1% | 3,5 |
| 34,1 / 3 | +372,2% | 100% | −11,6% | 109,6% | 3,4 |
| 25,0 / 7 | +370,1% | 98,0% | −20,1% | 135,6% | 2,7 |
| 25,0 / 3 (PipFall=+10 = domyślne autora) | +364,3% | 91,7% | −16,2% | 79,5% | 4,6 |
| 20,0 / 7 | +340,6% | 98,2% | −17,9% | 121,5% | 2,8 |
| **17,7 / 2 = P_D** | **+229,1%** | **100%** | **−13,3%** | **38,3%** | **5,98** |
| 21,1 / 4 | +193,4% | 100% | −11,6% | 93,1% | 2,1 |
| 34,1 / **4** | **−16,4%** | 42,9% | −18,1% | **166,3%** | — |
| 40,6 / **5** | **−71,7%** | 37,5% | **−73,4%** | **397,9%** | — |

**DOWÓD KLUCZOWY:** konfiguracje +398,5% i −71,7% mają **identyczne** PipFall
(−99), MinSMC (1), SL (2054,5), MaxOpen (5), BE i TrSL. Różnią się **wyłącznie
ryzykiem: 25% vs 40,6%**. Ten sam sygnał, ta sama geometria → **+398% vs −72%**.

**Mechanizm porażki:** przy ekspozycji 398% equity konto wyczerpuje wolny
depozyt. Bot wchodzi w kilka wielkich pozycji, idą przeciw, equity spada i nie
ma z czego otwierać kolejnych → **tylko 7–8 transakcji zamiast 41–45, same
LONG, zero shortów**, które ratowały pozostałe konfiguracje. Jedna pozycja
miała MAE **39,6% equity**.

**GRANICA: max ekspozycja kierunkowa > ~140% equity ⇒ katastrofa.** Wszyscy
zwycięzcy ≤135,6%, obaj przegrani 166,3% i 397,9%.

**Korekta wcześniejszego zapisu:** twierdzenie „przez 5 lat i ~600 transakcji
pełny stop nie został trafiony ani razu" jest NIEAKTUALNE — tutaj stopy były
trafiane wielokrotnie (win rate 37–43%). Ogon istnieje; wcześniejsze
konfiguracje po prostu na niego nie trafiły.

**⇒ Do realnych pieniędzy WYŁĄCZNIE P_D** (risk 17,7%, MaxOpen 2): nie jest
najwyższy nominalnie (6/9), ale ma **3× niższą ekspozycję** niż jakakolwiek
inna konfiguracja i najlepszy zwrot na jednostkę ryzyka.

---

**Werdykt: odtworzono realny, ale MAŁY fragment sygnału** (~10–20% przewagi).
Holdout dodatni w obu czystych latach → nie artefakt. Ale win rate spadł do
73–84%, czyli **poniżej progu opłacalności 83,7%**, a w 2022 (jedyne
bezpośrednie porównanie) bot bije rekonstrukcję kilkudziesięciokrotnie.
Resztę trzyma warstwa strukturalna SMC (order blocks, FVG, break of
structure). **Rekomendacja: NIE kontynuować odtwarzania wejścia jako
priorytetu** — dociągnięcie wymagałoby klasyfikatora na surowych oknach
cenowych (tygodnie pracy, niepewny wynik, realne ryzyko powtórzenia losu
„AI-trenera"). Praktyczna ścieżka: używać oryginalnego bota z ustawieniami
P_D i forward-testować na demo.

### ✅ Kontrola tikowa sygnału + wymiana z Arena.ai (2026-07-22) — NOWA KONTROLA KANONICZNA

Arena.ai wykazała na barach H1, że **losowe wejścia z tą samą geometrią wyjść
są też dodatnie** (mediana ~60–70% wyniku reguły) i zażądała raportowania
NADWYŻKI reguły nad tym baseline'em. Rekomendacja **przyjęta jako kanon** —
ale wykonana NA TIKACH rozstrzygnęła spór inaczej, niż wskazywały bary:

| (okno 2024-01–2026-07) | reguła | losowe (med / max, 10 seedów) | nadwyżka |
|---|---|---|---|
| **US500** (29M tików) | +25,7 R (240 trx, wr 92,5%) | +2,6 / +5,2 | **+23,2 R, bije 10/10** |
| **XAUUSD** (103M tików) | +57,3 R (603 trx, wr 92,9%) | +10,9 / +18,8 | **+46,4 R, bije 10/10** |

- **Rozjazd bary vs tiki:** na barach losowe wejścia dają 60–70% wyniku
  reguły; na tikach tylko +0,018–0,028 R/trx (3–5× mniej niż reguła).
  Solidnie dodatnia „geometria sama w sobie" to w dużej mierze **artefakt
  barowy**. Lekcja: dobra kontrola policzona na złych danych prowadzi do
  złego wniosku równie skutecznie jak brak kontroli.
- **Kontrola beta:** US500 — shorty LEPSZE per trx od longów (+0,133 vs
  +0,096) w rynku rosnącym cały okres → zdana. XAUUSD — shorty ~0 (+0,004),
  przewaga w longach, a okno częściowo in-sample (progi 0,70/0,30 z 2025/26)
  → **na złocie kwestia „alfa czy beta hossy" OTWARTA**.
- Przesiew M15 na 6 symbolach (wcześniejszy) miał w v1 dwa bugi (eksplozja
  składania, optymistyczna kolejność intrabar — wyniki typu +28M% to śmieć);
  v2 poprawiony, ale barowy → **zastąpiony kontrolą tikową**. NAS100:
  eksport za rzadki (~29 tys. tików/mies.) — nieużywalny, wymaga re-eksportu.

**KANON (obowiązuje każdy przyszły test wejścia):** raportuj nadwyżkę reguły
nad ≥10 seedami losowych wejść o tej samej liczbie transakcji, proporcji
long/short i z tego samego zbioru kandydatów, z identyczną geometrią wyjść
i kosztami — **liczoną na tikach**. Kryterium: reguła > max seedów.
Narzędzie: `research/quantlab_research/smc_tick_control.py`
(cache parquet odtwarzalny przez `ticks_convert.py`).

**Domknięcia z 2026-07-22 (wpisy 52–53 w experiments.jsonl):**
- **Sonda PipFall — wynik NEGATYWNY:** hipoteza „linia wyzwalacza = dołek_4H
  + (−PipFall)×0,1" obalona testem różnicowym na 6 konfiguracjach (PF −99…+10):
  0–10% wejść w promieniu $1 od linii, test odwrotny PF+10 rozjechany.
  Odległości wejść skalują się ze zmiennością (ATR), nie z pipsami — spójne
  z rekonstrukcją pos4. Reszta przewagi bota nadal w warstwie MinSMC;
  dalsze odtwarzanie wejścia NIE jest priorytetem.
- **„Alfa czy beta" na złocie — ZAMKNIĘTE:** shorty w krachach 2026-03/06:
  n=20, **wr 100%, R/trx +0,143** (najlepszy segment); w hossie −0,018 R/trx;
  longi w krachach −2,15R. Reguła poprawnie podąża za reżimem — crash-hedge
  potwierdzony na tikach, spójny z US500.
- **Sizing własnej reguły (603 trx, 43 straty ~−1R, serie do 4):** max DD
  przy risk 3/5/10/17,7% = −19/−30/−53/**−76%**. 17,7% Smart_Trade'a było
  utrzymywalne tylko przy wr ~100%. **Rekomendacja: 3–5%/trade, MaxOpen 2.**
- **Produkt:** `breakout_lab/QuantlabSmcPremiumDiscount.cs` — przejrzysty
  cBot z regułą (domyślnie risk 3%). Przed forward-demo: backtest tikowy
  użytkownika w cTrader + porównanie z silnikiem (test parzystości
  implementacji — lekcja Areny o rozjazdach implementacyjnych).

**Nadal otwarte:** re-eksport NAS100 (29k tików/mies. — nieużywalny);
tiki 3. instrumentu. *(DSR z licznikiem prób — POLICZONY, patrz niżej.)*

### ⛔ Reguła SMC premium/discount — BRAK certyfikowanej przewagi (2026-07-25)

DSR z licznikiem prób (`smc_dsr.py`, raport `research/reports/smc_dsr/`),
rodzina 27 wariantów: PREM {0,65; 0,70; 0,75} × DISC {0,25; 0,30; 0,35} ×
ATRM {0,8; 1,0; 1,2}, każdy liczony na tikach, Sharpe per transakcja z serii R.
Kryterium ex ante: DSR ≥ 0,95.

| okno | warianty dodatnie | kanoniczny 0,70/0,30/1,0 | DSR najlepszego |
|---|---|---|---|
| 2024-01…2026-07 (**okno doboru progów**) | 27/27 | +33,5R, wr 89,4% | **0,983** |
| 2022-01…2023-12 (**holdout**) | 1/27 | −5,8R, wr 83,3% | **0,140** |

Na oknie, na którym progi dobierano, wszystko wygląda na certyfikację. Na osi
2022–2023, której do wyboru progów NIE użyto, rodzina się rozsypuje: mediana
−7,6R, 26 z 27 wariantów ujemnych, DSR kanonicznego 0,039.

**Mechanizm, dlaczego DSR tu nie ochronił:** korekta na 27 prób jest mała
(wariancja Sharpe'ów rodziny 0,0015 → próg SR* zaledwie 0,079), bo rodzina
jest jednorodna — wszystkie warianty dzielą ten sam mechanizm i ten sam reżim.
Statystyka ekstremów mierzy RÓŻNORODNOŚĆ wariantów, a nie fakt, że całe okno
zostało wcześniej obejrzane. **DSR liczony na oknie doboru parametrów nie
chroni przed niczym — musi iść na oś nieoglądaną.**

**Korekta wcześniejszego zapisu:** „reguła przeżyła uczciwy test wg reguły
decyzji" (2026-07-23, po naprawie look-aheadu) było prawdą tylko o oknie
2024–2026. Nadwyżka nad 10 losowymi seedami z `smc_tick_control` jest
własnością tego okna (hossa złota z regularnymi korektami — kupowanie
dyskonta działa tam z definicji), nie własnością reguły.

**Konsekwencja:** `breakout_lab/QuantlabSmcPremiumDiscount.cs` zostaje
narzędziem badawczym (parytet implementacji), nie kandydatem do pieniędzy;
forward-demo tej reguły nie ma sensu przed znalezieniem konfiguracji, która
przechodzi holdout — a żadna z 27 nie przechodzi.

### ⛔ Próba POBICIA bota na 2026 — bot wyciska 92% sufitu (2026-07-25)

Decyzja użytkownika: skoro reguły wejścia nie udało się odgadnąć, ocenianie
kandydatów po 2022–2025 jest ocenianiem w cudzym reżimie — liczy się 2026.
Zrobione (`y2026_lab.py`, raport `research/reports/y2026/`), z podziałem
w czasie wewnątrz roku: uczenie I–IV, ocena V–VII, progi wyłącznie z I–IV.
Podejście zmienione: nie imitujemy wejść bota (obalone), tylko uczymy modelu
**wprost tego, co przy JEGO geometrii wyjść daje dodatnie R** — konkurencja,
nie imitacja. Geometria dosłownie P_D, więc R są w tej samej jednostce.

Wynik na V–VII 2026 (siatka M5, 2 sloty):

| | n | suma R | wr | R/trx |
|---|---|---|---|---|
| **sufit ex post** (zna przyszłość, optymalny harmonogram) | 119 | **+25,6** | 100% | +0,215 |
| **bot P_D** | 124 | **+23,7** | 100% | +0,191 |
| nasz model | 15 | −3,6 | 60% | −0,242 |
| kontrola losowa (10 ziaren) | ~15 | mediana −2,6 | | |
| zawsze long | 36 | −4,5 | 72% | −0,126 |

**Odkrycie główne: bot wyciska 92,3% sufitu.** Przy tej geometrii wyjść w tym
oknie nie ma miejsca na pobicie — górna granica leży 8% nad nim i wymaga
znajomości przyszłości. Przewaga musiałaby przyjść ze **zmiany geometrii albo
innego instrumentu**, nie z lepszego wybierania momentów. (Zastrzeżenie: bot
wchodzi intrabar i zamyka szybciej — mediana trzymania 10,1 h vs nasze 23,1 h,
prawdopodobnie `DailyProfitTarget` — więc recyklinguje sloty sprawniej; przy
siatce M15 sufit +20,5R był PONIŻEJ jego wyniku.)

**Uczenie na 2026 nie przenosi się nawet na 2026.** Ten sam model: trening
I–IV +17,6R przy wr 98,3%, test V–VII −3,6R przy wr 60% — gorzej niż losowo.
Przegląd 12 wariantów (2 modele × 6 progów): **wszystkie ujemne na teście**,
a im ostrzejszy próg (lepszy trening), tym gorszy test. Ta sama sygnatura co
„AI-trener" i „system nagród"; **zawężenie do jednego roku jej nie usuwa** —
to nie był problem doboru epoki.

**Wysokie win rate niczego nie dowodzi:** sufit i bot mają 100%, kontrola
losowa 72–78%, nasz model w treningu 98%. Ta geometria (szeroki stop, ciasny
trailing po BE) produkuje wysokie wr dla dowolnego wejścia — różnicuje
dopiero suma R.

### ⛔ Odtworzenie reguły wejścia — NIEUDANE, sufit zmierzony (2026-07-25)

Na prośbę użytkownika („spróbuj odtworzyć działanie tego cBota") zrobiona
pełna próba z 2502 wejść bota w 16 konfiguracjach o RÓŻNYCH parametrach
(`smc_reverse.py`, raport `research/reports/smc_reverse/`). Trzy prerejestrowane
hipotezy, wszystkie rozstrzygnięte:

- **PipFall jako POZIOM pod dołkiem 4H — odrzucone.** Rozrzut odległości ceny
  wejścia od dołka `BarsLookUp` zamkniętych barów 4H to ~3 ATR i **nie
  przesuwa się** z parametrem (−81 → −1,21 ATR; −85 → +0,85; +10 → +2,13).
  Potwierdza sondę z 22.07, tym razem na 7 konfiguracjach i w jednostkach ATR
  (poprzednia liczyła w cenie — przy złocie 1800→4300 to myli epoki).
- **Świeże ekstremum jako wyzwalacz — odrzucone jako informatywne.** Wejścia
  faktycznie siedzą przy biegnącym ekstremum formującego się bara 4H
  (mediana 0,0–0,3 ATR), ale **częstość bazowa takiego momentu to ~50% barów
  M5** — w środku bara 4H cena prawie zawsze jest przy którymś ze swoich
  biegnących ekstremów. Filtr (MinSMC) przepuszcza 0,1–2% kandydatów, czyli
  **cała selekcja siedzi w filtrze**.
- **Filtr odtwarzany uczeniem nadzorowanym — kryterium niespełnione.**
  Prerejestrowany próg AUC > 0,75 na nieoglądanym okresie; osiągnięte
  **0,672** (podział czasowy w tych samych konfiguracjach; kontrola
  permutacyjna 0,475) i **0,660** (train 2022+2025 → test 2026; kontrola
  0,494). Reguła bije każde z 5 ziaren kontroli — struktura jest realna, ale
  za słaba, żeby wskazać moment wejścia.

Ważność cech mówi, co model naprawdę złapał: momentum M5 (0,097), odległości
od ekstremów (0,02–0,03), reżim zmienności (0,016) — czyli **KIEDY bot jest
aktywny**, nie **CO wybiera**; zakodowane cechy strukturalne SMC (sweep,
premium/discount dnia) mają wagę ~0.

Poprawka metodyczna wielokrotnego użytku: **przestrzeń negatywna musi być
cenzurowana zajętością slotów** (bot z `MaxOpenPositions=2` nie MÓGŁ wejść,
mając komplet pozycji — to nie jest jego decyzja „nie"). `entry_mining.py`
v1 tego nie robiła i w dużej części uczyła się limitu pozycji.

Uwaga do miar: `lift top-N` jest zawyżony przy skorelowanych wierszach (ten
sam moment rynku występuje raz na konfigurację) — kontrola permutacyjna daje
tam 1,29 zamiast 1,0. **Rozstrzyga AUC.**

Dalsze dociąganie wymagałoby uczenia reprezentacji na oknach cenowych — czyli
ścieżki, przed którą ostrzega werdykt „AI-trener". Wartość dla pieniędzy
zostaje tam, gdzie była: forward-test demo ORYGINAŁU na P_D, nie klonowanie.

## 🟡 breakout_lab — własny przejrzysty bot dwukierunkowy — NAJMNIEJ ZŁY wynik (2026-07-21)

Własny bot (`research/quantlab_research/breakout_lab/`): wybicie kanału
Donchiana long/short + trailing ATR + breakeven, sizing frakcją ryzyka 1%,
fille ask/bid + margin-gate + komisja + swap. Uczciwy protokół
TRAIN→OOS→HOLDOUT→szum. **Uwaga metodologiczna:** pierwsza wersja miała
look-ahead (`bars.index` = lewa krawędź bara traktowana jak zamknięcie) →
100% trafień/0 strat; naprawione (bar po prawej krawędzi), test regresyjny
pilnuje.

- STAGE A wybrał m15 na TRAIN; **m15 ZAWIÓDŁ OOS (suma −17%)** — sam wybór TF
  po medianie okien TRAIN był kruchy/przeuczony.
- Post-hoc: h1 + multi-day generalizuje lepiej (OOS +9,3%), ale ~cały zysk
  z shortów w 2 krachach 2026 = ryzyko loterii. Wybór h1 po OOS = skażenie.
- **HOLDOUT (10 nietkniętych miesięcy, prereg reguła):** h1_hold suma **+2,6%**,
  mediana **+0,1%**, min miesiąc −5,4%, 5/10 dodatnich, **bije GBM 2/3**
  (wyraźnie 2026-02: real +1,9% nad wszystkimi seedami szumu).

**Werdykt: przewaga NIE potwierdzona (mediana miesiąca ≈ 0, ≥15 prób → DSR
nie certyfikuje), ale pierwsza strategia projektu, która NIE jest wyraźnie
gorsza od szumu na holdoucie.** Dwie trwałe właściwości: (a) dwukierunkowość —
short realnie zarabia w krachach (crash-hedge, czego chciał użytkownik),
(b) kontrola ryzyka — nie zaorze konta. **To NIE maszynka a la +2775%
(in-sample).** Rekomendacja: jedyny kandydat wart forward-testu DEMO ≥4 tyg.
przy 0,5–1% ryzyka; realne pieniądze dopiero, jeśli cienka przewaga holdoutu
utrzyma się na żywo. Wpisy `*-breakout-lab` w experiments.jsonl.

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
