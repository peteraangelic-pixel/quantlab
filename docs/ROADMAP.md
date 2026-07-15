# Roadmapa

Każdy etap ma kryterium wyjścia — nie przechodzimy dalej bez jego spełnienia.
Etapy 1–3 NIE czekają na zakończenie Etapu 0: gdy recorder zbiera dane w tle,
równolegle budujemy replay, backtester i arenę — na danych, które już są
(każda godzina nagrywania od razu nadaje się do developmentu).

## Etap 0 — Dane (DZIAŁA W TLE)
Recorder nagrywa ticki 24/5 dla koszyka symboli do Parquet. Źródło: FIX
QUOTE (od razu) i/lub Open API (po zatwierdzeniu aplikacji KYC).
**Wyjście:** ≥ 2 tygodnie ciągłych danych bez luk (poza weekendami),
dashboard sanity-check w Pythonie (liczba ticków/h, spread w czasie).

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

## Etap 2 — Baseline + wybór instrumentu
Cechy z ticków (mikrostruktura: imbalance, tempo ticków, zmiany spreadu,
korelacje międzyrynkowe w oknach), LightGBM, walidacja walk-forward,
deflated Sharpe. Empiryczny ranking instrumentów (koszt vs zmienność).
**Wyjście:** raport: czy istnieje JAKIKOLWIEK sygnał po kosztach i gdzie.
Pipeline gotowy 2026-07-15 (features.py, walkforward.py, baseline_lgbm.py,
rejestr research/experiments.jsonl); pierwszy przebieg na 20 h danych:
IC ~0 (szum) — werdykt dopiero po >=2 tygodniach nagrań i na wielu
instrumentach. Model konta (margin, sizing, bankructwo) — do backtestera
przy risk managerze (Etap 5).

## Etap 3 — Warstwa kontekstu (LLM + kalendarz)
Ingest kalendarza ekonomicznego (czas publikacji znany z góry) + lokalny
LLM (Ollama, np. Qwen) do ekstrakcji zdarzeń z nagłówków → cechy reżimowe
i okna blackout. **Wyjście:** cechy makro w pipeline, mierzalny wpływ na
walidację.

## Etap 4 — Odkrywanie strategii (ewolucja offline)
Symboliczna regresja cech (GP) + CMA-ES/MAP-Elites nad parametrami
strategii w symulatorze z Etapu 1. Rejestr eksperymentów, protokół
anty-overfitting z DECISIONS.md. **Wyjście:** portfel ≤ 5 zróżnicowanych
strategii przeżywających holdout.

## Etap 5 — Wykonanie (Rust) + demo
Rozszerzenie crates/ctrader o zlecenia (ProtoOANewOrderReq, 2106) i
zdarzenia egzekucji; risk manager (limity dzienne, max pozycja, blackout).
Demo = test INTEGRACYJNY (poprawność, stabilność, rekonekty), nie dowód
edge'u — wypełnienia demo są nierealistycznie dobre. **Wyjście:** tydzień
bezawaryjnej pracy na demo, PnL logowany tick-po-ticku.

## Etap 6 — Mikro-live
Minimalny wolumen na rachunku realnym. Porównanie poślizgu i wypełnień
live vs założenia backtestu → kalibracja symulatora. Dopiero live mówi
prawdę o kosztach. **Wyjście:** różnica live/backtest < ustalony próg.

## Etap 7 — Skalowanie badań
Retrening ciągły, monitoring dryfu, kolejne generacje strategii.
