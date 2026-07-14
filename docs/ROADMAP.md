# Roadmapa

Każdy etap ma kryterium wyjścia — nie przechodzimy dalej bez jego spełnienia.

## Etap 0 — Dane (TERAZ)
Recorder nagrywa ticki 24/5 dla koszyka symboli do Parquet.
**Wyjście:** ≥ 2 tygodnie ciągłych danych bez luk (poza weekendami),
dashboard sanity-check w Pythonie (liczba ticków/h, spread w czasie).

## Etap 1 — Uczciwy backtester (Python, potem port do Rust)
Symulator na tickach: spread z danych (nie stały!), prowizja Pepperstone
(7 USD/lot round-trip na Razor), model poślizgu i latencji (params z góry
pesymistyczne). **Wyjście:** strategia losowa traci dokładnie koszty;
strategia buy&hold odtwarza ruch ceny; testy jednostkowe księgowości PnL.

## Etap 2 — Baseline + wybór instrumentu
Cechy z ticków (mikrostruktura: imbalance, tempo ticków, zmiany spreadu,
korelacje międzyrynkowe w oknach), LightGBM, walidacja walk-forward,
deflated Sharpe. Empiryczny ranking instrumentów (koszt vs zmienność).
**Wyjście:** raport: czy istnieje JAKIKOLWIEK sygnał po kosztach i gdzie.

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
