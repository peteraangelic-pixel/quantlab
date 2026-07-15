# Decyzje architektoniczne i ocena metod

Stan: 2026-07-14. Ten dokument tłumaczy, co wchodzi do projektu, co później,
a co odrzucamy — i dlaczego. Kolejność ma znaczenie: metody „później" mają
sens dopiero, gdy istnieje baseline i uczciwa walidacja, inaczej nie da się
stwierdzić, czy cokolwiek wnoszą.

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
tabela z liczbami, nie przekonanie.
