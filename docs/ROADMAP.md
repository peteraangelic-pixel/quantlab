# Roadmapa

Każdy etap ma kryterium wyjścia — nie przechodzimy dalej bez jego spełnienia.
Etapy 1–3 NIE czekają na zakończenie Etapu 0: gdy recorder zbiera dane w tle,
równolegle budujemy replay, backtester i arenę — na danych, które już są
(każda godzina nagrywania od razu nadaje się do developmentu).

## Etap 0 — Dane (DZIAŁA W TLE; kryterium „2 tygodnie" dojrzewa ~28.07)
Recorder nagrywa ticki 24/5 dla koszyka symboli do Parquet. Źródło: FIX
QUOTE (od razu) i/lub Open API (po zatwierdzeniu aplikacji KYC).
**Wyjście:** ≥ 2 tygodnie ciągłych danych bez luk (poza weekendami),
dashboard sanity-check w Pythonie (liczba ticków/h, spread w czasie).

Stan 2026-07-16 — infrastruktura GOTOWA, zbieramy dane:
- Dashboard sanity: `python -m quantlab_research.sanity data/ticks`
  (pokrycie/spread/luki, zdrowie zegara z tempem dryfu, detektory
  „zamrożony"/„prawie brak danych"; kod wyjścia 0/1/2 jako bramka).
- Autostart po restarcie/awarii: `ops/install-recorder-task.ps1`
  (zadanie QuantlabRecorder, trigger AtStartup, restart 999×/1 min).
- Zegar: `ops/enable-time-sync.ps1` (w32time Automatic, poll 900 s);
  dryf 90 ms/h opanowany, offset ~14 ms. Szczegóły: `ops/README.md`.
- Znane: XTIUSD nie streamuje na demo, EURUSD ma zerowe spready
  (patrz DECISIONS.md → „Zegar i jakość feedu”).

## Etap 1 — Uczciwy backtester (Python, potem port do Rust) — GOTOWY (v1)
Symulator na tickach: spread z danych (nie stały!), prowizja Pepperstone
(7 USD/lot round-trip na Razor), model poślizgu i latencji (params z góry
pesymistyczne). **Wyjście:** strategia losowa traci dokładnie koszty;
strategia buy&hold odtwarza ruch ceny; testy jednostkowe księgowości PnL.
Zrealizowane 2026-07-15: `research/quantlab_research/backtest.py`
(+ strategies.py, validate_backtest.py, testy w research/tests). Kryteria
zweryfikowane na syntetykach (13 testów) i na 80 tys. realnych ticków
XAUUSD (buy&hold co do centa; losowa wiązka: net+koszty==gross co do centa).
Otwarte na później: PnL w walucie konta dla par nie-USD (USDJPY), swapy
overnight (nieistotne przy scalpingu), kalibracja poślizgu z Etapu 6.

## Etap 1.5 — Virtual Trading Arena
Środowisko, w którym N agentów (docelowo setki) dostaje identyczny strumień
ticków — z Replay Engine (research/quantlab_research/replay.py) albo na
żywo — i prowadzi papierowe portfele wyceniane przez backtester z Etapu 1.
Żaden agent nie wysyła zleceń do brokera; wszystkie decyzje są logowane.
Arena służy do PORÓWNYWANIA strategii na identycznych danych, ale selekcja
zwycięzców podlega protokołowi anty-overfitting (wyniki „na żywo w arenie"
to wciąż tylko jedna próbka — nie zastępują walidacji walk-forward).
**Wyjście:** arena odtwarza dzień ticków dla ≥ 100 agentów szybciej niż
w czasie rzeczywistym, z deterministycznym wynikiem przy powtórce.
Zrealizowane 2026-07-15: `research/quantlab_research/arena.py`
(multiprocessing, determinizm i zgodność równoległy==sekwencyjny pod
testami; benchmark na realnych tickach w opisie PR).

## Etap 2 — Baseline + wybór instrumentu (WERDYKT WYDANY 2026-07-18)
Cechy z ticków (mikrostruktura: imbalance, tempo ticków, zmiany spreadu,
korelacje międzyrynkowe w oknach), LightGBM, walidacja walk-forward,
deflated Sharpe. Empiryczny ranking instrumentów (koszt vs zmienność).
**Wyjście:** raport: czy istnieje JAKIKOLWIEK sygnał po kosztach i gdzie.
Pipeline gotowy 2026-07-15 (features.py, walkforward.py, baseline_lgbm.py,
rejestr research/experiments.jsonl); pierwszy przebieg na 20 h danych:
IC ~0 (szum). Model konta (margin, sizing, bankructwo) — do backtestera
przy risk managerze (Etap 5).

Dołożone 2026-07-16: `deflated_sharpe.py` (PSR, SR* = oczekiwane maksimum
z N prób, DSR, minTRL) + `reselection.py` (harness walk-forward: top-K IS →
OOS vs kontrole losowa/wszystkie, corr rang, DSR zwycięzcy).

**Werdykt formalny 2026-07-18** (`run_stage2_verdict.py`, decyzja: nie
czekamy do 28.07; 80 h ticków XAUUSD, 400 trend_followerów, kryteria
ex ante): **BRAK dowodu sygnału** — DSR 7.7e-11 (próg 0.95), wszystkie
Sharpe OOS ujemne (selekcja −0.28 > losowa −0.35 > wszystkie −0.56).
Kluczowe: kontrola permutacyjna daje TĘ SAMĄ corr rang (0.60 vs 0.58)
i tę samą „przewagę" selekcji — corr rang IS↔OOS mierzy tu trwałą
strukturę przekrojową KOSZTÓW, nie sygnał czasowy; szczegóły i wniosek
metodologiczny: DECISIONS.md → Werdykty, wpis w experiments.jsonl.

Dołożone 2026-07-17: `instrument_ranking.py` — ranking dzienna σ / koszt RT
(spread z WŁASNYCH nagrań + prowizja SPECS). Pierwszy przebieg (~2.3 dnia,
wstępny): NAS100 390.7 > XAUUSD 247.5 > US500 223.8 > BTCUSD 156.9 >
USDJPY 79.1; EURUSD/XTIUSD poza oceną (flagi jakości demo). Koszt
przetasowuje kolejność względem samej zmienności (BTC z 1. na 4.).
Cotygodniowy automat baseline: `ops/install-weekly-baseline-task.ps1`
(LOKALNY — ticki nie są w repo; sanity gate + wpisy do experiments.jsonl).

## Etap 2.5 — Desk: papierowy terminal live + HF Microstructure Lab (NOWY, 2026-12-30)

Pomost między badaniem (Etapy 2–4) a wykonaniem (Etap 5): zamknięty desk
świeca→wskaźnik→sygnał→risk→broker→log→raport, dashboard na żywo, serwer MCP
dla AI, nocna pętla walk-forward. Wszystko paper/testnet, sterowane z GitHub
Actions (cron = rola Prefect z posta @Lipdryy). Szczegóły: `docs/DESK.md`.

Zrealizowane 2026-12-29/30 (`research/quantlab_research/desk/`, 278 testów):
- bars/indicators/signals (6 strategii wagowych), risk (kill switch z
  flatten, limity), PaperBroker + **MakerBroker** (maker-only, 2 bp —
  liczbą: 200 transakcji/dzień = drag 10%/dzień na takerze vs 2% na makerze),
  portfolio, store JSONL/Parquet/Timescale, report HTML, dashboard
  (WebSocket live + statyczny REPLAY na GitHub Pages z REALNYM BTC/USDT
  z OKX przez CCXT), mcp_server (11 narzędzi), live.py (fallback 5 giełd),
  microstructure.py (OFI z artykułu @Naiivy9), learning.py (walk-forward
  expanding + **deflated Sharpe** próg 0.95 + rejestr + retrain).
- Workflows: backtest.yml (matrix 12 równoległych), desk-live.yml (cron 30 min),
  dashboard-pages.yml (cron 1 h → gh-pages), hflab.yml (cron nocny).
- Dyscyplina działa: OFI na szumie ma OOS PnL +644, ale **DSR 0.38 →
  accepted=False** — protokół odrzuca (dokładnie cel protokołu).

Dodane 2026-12-30 z analizy 10 postów X (`docs/POSTY-ANALIZA-2026-12-30.md`)
— **lista 7-punktowa WDROŻONA** (testy: 323 pass):
1. ✅ **memory_gate.py** — pamięć strat: patterny z faktów wejścia, brama
   SKIP/WATCH/clear, nigdy nie zmienia rozmiaru (@0xGull).
2. ✅ **audit_skips()** — niedzielny audyt: dumped/flat/up bez look-ahead;
   miss_rate > 20% = pamięć zbyt luźna.
3. ✅ **trail_stop + gap_fade** w signals.py — matrix CI 8 strategii × 2
   seedy; hipotezy do walidacji (@evanmori).
4. ✅ **approvals.py + MCP** — ticket-ID approval (HyperGrok Ask-first):
   set_risk/resume wymagają ticketu zatwierdzonego poza czatem, ticket
   jednorazowy z TTL; kill bez ticketu.
5. ✅ **filtry volume + trend** w composite_vote (@TheoShipsIt, bez 25×);
   BTC-filter jako proxy EMA, pełny cross-market w crossmarket.py.
6. ✅ **fivemin.py** — symulator 5-min UP/DOWN BTC, paper only (TWAP 60s,
   remis→UP, pas cen 5–70¢, selekcja okien, pauza po 3 stratnych dniach);
   ceny = heurystyka (badamy selekcję, nie realny PnL); live=True → ValueError.
7. ✅ **tradememory.py** — eksport rekordów strat do schematu tradememory
   z łańcuchem SHA-256; realny serwer opcjonalnie poza repo (plugin MCP).

**Wyjście z etapu:** 4 tygodnie cronów bez awarii + memory-gate audytowany
z miss_rate < 20% + przynajmniej jedna konfiguracja z DSR ≥ 0.95 na danych
z CCXT (nie syntetycznych) → dopiero wtedy rozmawiamy o Etapie 5 na realnym
rachunku demo.

## Etap 3 — Warstwa kontekstu (kalendarz + LLM offline) — CZĘŚCIOWO GOTOWY
Ingest kalendarza ekonomicznego (czas publikacji znany z góry) + lokalny
LLM do ekstrakcji zdarzeń → cechy reżimowe i okna blackout.
**Wyjście:** cechy makro w pipeline, mierzalny wpływ na walidację.

Zrobione: `crossmarket.py` (lead-lag + Granger vs FRED), `fred.py` (8 serii
w `research/data_cache/`), `events.py` (event study FOMC/CPI + blackout_mask,
daty w `research/data/events/`), `textfeatures.py` (text→feature z kontrolą
słownikową). **Wynik badawczy: makro to cechy REŻIMOWE, nie prognostyczne**
(DECISIONS.md → Werdykty). Domknięte 2026-07-17: ingest tekstów FOMC
(`fomc_texts.py`, 32 komunikaty) + walidacja text→feature — ani słownik,
ani lokalny LLM (~7.5B) NIE dają sygnału KIERUNKOWEGO na złocie
(DECISIONS.md → Werdykty); stance/uncertainty zostają jako cechy reżimowe,
nie predyktor. Otwarty trop: okna zmienności per instrument (Eksp. 7)
jako blackout/model kosztów — **najmocniejszy trop projektu**.

## Etap 4 — Odkrywanie strategii (ewolucja offline)
Symboliczna regresja cech (GP) + CMA-ES/MAP-Elites nad parametrami
strategii w symulatorze z Etapu 1. Rejestr eksperymentów, protokół
anty-overfitting z DECISIONS.md. **Wyjście:** portfel ≤ 5 zróżnicowanych
strategii przeżywających holdout.

Przedsionek gotowy: `trend_follower` (parametryzowana rodzina; osie
odwaga/cierpliwość = przyszłe osie behawioralne MAP-Elites).
**OSTRZEŻENIE przed wejściem w ten etap:** pętla „obserwuj → poprawiaj →
powtórz" generuje rosnące krzywe NIEZALEŻNIE od obecności sygnału (dowód:
DECISIONS.md → „AI-trener" — trener idealny na czystym szumie „poprawił"
boty najlepiej ze wszystkich). Ewolucja bez deflated Sharpe i kontroli
na szumie produkuje wyłącznie przeuczenie. Potwierdzone wprost 2026-07-18
(`reward_training.py`): ewolucja nagradzana zyskiem +12 492 USD na
treningu → −5 935 USD OOS (gorzej niż ślepe szukanie), a na szumie bez
sygnału „poprawiała się" jeszcze bardziej (DECISIONS.md → Werdykty).

## Etap 5 — Wykonanie (Rust) + demo
Rozszerzenie crates/ctrader o zlecenia (ProtoOANewOrderReq, 2106) i
zdarzenia egzekucji; risk manager (limity dzienne, max pozycja, blackout).
Demo = test INTEGRACYJNY (poprawność, stabilność, rekonekty), nie dowód
edge'u — wypełnienia demo są nierealistycznie dobre. **Wyjście:** tydzień
bezawaryjnej pracy na demo, PnL logowany tick-po-tick.

Przedsionek zrealizowany 2026-07-17: `crates/trader` — CLI zleceń przez
FIX TRADE (port 5212; NewOrderSingle market, pozycje 35=AN/AP, zamykanie
przez PosMaintRptID 721). Bezpieczniki: tylko host demo, twarde sufity
wolumenu per symbol, symbol spoza listy = odmowa. Smoke na żywo przeszedł
(XAUUSD 1 oz open→close, pozycja 52626299); jednostki tagu 38 POTWIERDZONE:
1 = 1 oz = 0.01 lota. Mapa symbol→ID ze zrzutu recordera (fix_symbols.tsv)
— NIE otwieramy drugiej sesji QUOTE (wykopałaby recordera).

Zrealizowane 2026-07-17 (2): `crates/runner` — runner agentów NA ŻYWO przez
Open API (kanoniczny silnik): spoty → agenci → ProtoOANewOrderReq market,
audyt/reconcile/kill-switch/limity jak crates/trader + strażnik jednostek
(Open API: volume w 0.01 jednostki bazowej; 0.05 BTC = 5, potwierdzone
fillami). Archetypy: trend_follower z bramką okien zmienności vs bez, ich
papierowe bliźniaki i kontrole losowe — jeden proces, ten sam strumień.
Raport okresowy przez LLM (LM Studio, tylko opis — zero decyzji). Smoke
live przeszedł (10 round-tripów BTCUSD, live vs paper-twin −10.71 vs
−10.70 USD → poślizg demo ≈ 0); wyniki sesji → research/experiments.jsonl.

Dołożone 2026-07-18: testy awarii tradera (`crates/trader`, KROK C) —
wykryły i naprawiły realny bug reconcile (35=H z tagiem 55 = reject
maskujący zlecenie WYPEŁNIONE; fix: 35=H tylko ClOrdID, tylko
ORDER_NOT_FOUND rozwiązuje jako niewysłane); wstrzykiwanie awarii
`QL_CHAOS`. Backfill luk demo-feedu przez Open API
(`crates/recorder/src/bin/backfill.rs`, ProtoOAGetTrendbarsReq).
Arena LLM na żywo (`runner llm`, autoryzowany wyjątek) — 7 modeli LM
Studio na koszyku krypto: żaden nie zarobił po kosztach (DECISIONS.md
→ Werdykty). Kanoniczny status wykonania: parytet live vs paper ≈ 0.

## Etap 6 — Mikro-live
Minimalny wolumen na rachunku realnym. Porównanie poślizgu i wypełnień
live vs założenia backtestu → kalibracja symulatora. Dopiero live mówi
prawdę o kosztach. **Wyjście:** różnica live/backtest < ustalony próg.

## Etap 7 — Skalowanie badań
Retrening ciągły, monitoring dryfu, kolejne generacje strategii.

Dołożone 2026-12-30 (z analizy postów, `docs/POSTY-ANALIZA-2026-12-30.md`):
kandydaci na orkiestrację „many desks" — `a2aproject/A2A` (komunikacja
agent-agent), `mem0ai/mem0` (pamięć persistent między sesjami),
`BerriAI/litellm` (routing modeli), `Arize-ai/phoenix` (observability) —
łączą desk + hflab + forward monitor w jeden układ, gdy będzie ich więcej
niż jeden (@thegreatest_sv). Odrzucone z postów: leverage 25× (marketing),
pump.fun execution (Solana wallet + rug-pull poza zakresem), sports/odds
arbitrage (legalność PL), copy-boty Telegram (affiliate).
