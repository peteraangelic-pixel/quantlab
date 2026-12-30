# Desk — papierowy system tradingowy „z posta" (wariant quantlab)

Post @Lipdryy z 28.12.2026 wymienia 10 darmowych repo i obiecuje „AI trading
system that works 24/7". Ten dokument mówi: **co z tego zbudowaliśmy**, jak to
uruchomić, oraz **3 pomysły** na maksymalne wykorzystanie tych narzędzi
(w tym równoległe, na darmowych runnerach GitHub Actions).

## 1. Mapa: 10 narzędzi z posta → desk quantlab

| # | Narzędzie z posta | Rola | Odpowiednik w quantlab | Status |
|---|---|---|---|---|
| 1 | FastMCP | „ręce" AI | `desk/mcp_server.py` (FastMCP: status/metryki/limity/kill) | ✅ |
| 2 | CCXT | giełdy | `desk/broker.py::CCXTMarketData` + `desk/live.py` (tylko odczyt, bez kluczy) | ✅ |
| 3 | TimescaleDB | pamięć | `desk/store.py` (JSONL/Parquet teraz, `TimescaleStore` opcjonalnie) | ✅/opcja |
| 4 | TA-Lib | wskaźniki | `desk/indicators.py` (własne numpy: RSI/MACD/EMA/BB/Donchian/ATR) + testy różnicowe z ta-lib | ✅ |
| 5 | Jesse | backtesting | `desk/desk.py` (świeca→wskaźnik→sygnał→risk→broker→log) + `research/backtest.py` na tickach | ✅ |
| 6 | skfolio | portfel | `desk/portfolio.py` (wagi inv_vol/equal/min_var, korelacje, turnover) | ✅/lite |
| 7 | Freqtrade | wykonanie | `desk/broker.py::PaperBroker` (paper; live-exec = ROADMAP Etap 5, świadomie nie teraz) | ✅/paper |
| 8 | Prefect | harmonogram | **GitHub Actions cron** (`.github/workflows/desk-live.yml`) + matrix równoległych jobów | ✅ |
| 9 | KLineChart | wykresy | `desk/dashboard.py` (canvas OHLC + EMA + markery transakcji, WebSocket) | ✅ |
| 10 | QuantStats | raporty | `desk/report.py` (self-contained HTML; `try_quantstats` gdy pakiet obecny) | ✅ |

Zasada z posta jest zachowana 1:1: *prices → signal → backtest → position
size → order → log → report → repeat* — tylko bez Groka w pętli decyzyjnej
(zgodnie z `docs/DECISIONS.md`: AI pyta, kod egzekwuje).

### 1a. Pełna unia narzędzi ze WSZYSTKICH postów (3 posty → 20 narzędzi)

Postów w rozmowie było trzy: @Lipdryy (28.12), @DeFiTracer (27.12) i
@PunkChainer (27.12, es). Po deduplikacji: **20 unikalnych narzędzi**.

| Narzędzie | W postach | Status w quantlab |
|---|---|---|
| Freqtrade | L+D+P | ✅ PaperBroker (live-exec = Etap 5) |
| Jesse | L+D+P | ✅ własny backtester tickowy + desk |
| CCXT | L+D | ✅ `live.py` / `CCXTMarketData` (read-only) |
| TradingAgents | D+P | 🔜 warstwa kontekstu LLM (Etap 4) |
| ai-hedge-fund (virattt) | D+P | 🔜 jw. (analizy, nie decyzje) |
| Qlib (Microsoft) | D+P | 🔜 ML pipeline (Etap 3, LightGBM baseline) |
| Hummingbot | D+P | 🔜 market making (Etap 5/6) |
| NautilusTrader | D+P | 🔜 silnik event-driven (Rust core — pasuje do quantlab) |
| FastMCP | L | ✅ `mcp_server.py` (11 narzędzi) |
| TimescaleDB | L | ✅ `store.py` (opcjonalny) |
| TA-Lib | L | ✅ wskaźniki własne + testy różnicowe |
| skfolio | L | ✅ lite: `portfolio.py` |
| Prefect | L | ✅ rola pełniona przez GitHub Actions |
| KLineChart | L | ✅ `dashboard.py` (canvas) |
| QuantStats | L | ✅ `report.py` (+ opcjonalny quantstats) |
| Codex (OpenAI) | D | 🔜 agent CLI — może używać serwera MCP |
| VectorBT | D | 🔜 szybkie skany parametrów (Etap 3) |
| FinGPT | P | 🔜 sentyment jako feature (Etap 4) |
| FinRL | P | 🔜 eksperymenty RL (dopiero po walk-forward) |
| FinRobot | P | 🔜 jw. TradingAgents |

Legenda: L = Lipdryy, D = DeFiTracer, P = PunkChainer. Narzędzia LLM-owe
(TradingAgents, ai-hedge-fund, FinGPT, FinRL, FinRobot, Codex) są świadomie
poza pętlą decyzyjną — patrz `docs/DECISIONS.md`.

## 2. Jak uruchomić

```bash
python -m venv .venv && .venv/bin/pip install -e "./research[desk]"

# doctor: co jest zainstalowane
quantlab-desk doctor

# backtest: syntetyczne dane (deterministyczne), raport + JSON
quantlab-desk backtest --strategy vote --n 1500 --report report.html

# backtest na prawdziwych danych publicznych (CCXT, bez kluczy):
quantlab-desk backtest --source ccxt --exchange binance --symbol BTC/USDT \
  --timeframe 1m --n 1500 --strategy vote

# dashboard NA ŻYWO (http://localhost:8000):
quantlab-desk run --port 8000 --strategy vote

# serwer MCP dla agenta AI (Claude/Grok/Codex):
quantlab-desk mcp
```

Bezpieczniki: `--max-position-pct 0.5 --max-daily-loss 0.05 --max-drawdown 0.15
--max-orders-per-hour 120` (domyślne, patrz `desk/risk.py`).

## 3. Co się dzieje w desku (jedna świeca)

```
zamknięta świeca (Bar)
  → compute_indicators (RSI/MACD/EMA/BB/Donchian/ATR — numpy, O(n))
  → SignalContext → strategia → Signal(target_weight)   # waga kapitału, nie sztuki
  → RiskManager.check                                    # clamp + kill switch
      → PaperBroker.market_order (fill niekorzystny + prowizja)
  → decyzja: JSONL + event do WebSocketów dashboardu
  → equity → metryki (Sharpe/Sortino/Calmar/DD/expectancy)
```

Detale implementacyjne, które ustrzegły nas przed klasycznymi błędami:

- **SIZER po stronie risk, nie strategii** — strategia mówi „50% kapitału
  long", risk zamienia na jednostki i klampuje do limitów (jak w artykule:
  „size so one bad hour can't kill the account").
- **Donchian bez off-by-one** — kanał liczony z `n` POPRZEDNICH świec
  (`close` nigdy nie przebije `max(high)` własnej świecy).
- **Warmup = NaN** — wskaźniki zanim dojdzie rozgrzewka to NaN, strategie
  wtedy nie handlują (test `test_desk_warmup_no_instant_trade`).
- **Run == live** — `run()` liczy wskaźniki raz na całej serii (O(n)),
  a wynik jest BIT-W-BIT równy pętli `on_bar` bar po barze
  (test `test_desk_no_lookahead_run_equals_incremental`).
- **JSON bez NaN** — snapshot desku jest sanityzowany, bo przeglądarka
  (WebSocket + `JSON.parse`) nie zna NaN.
- **Kill switch spłaszcza** — trip ryzyka od razu zamyka pozycję (redukcja
  ryzyka jest dozwolona mimo blokady nowych zleceń).

## 4. Trzy pomysły na wykorzystanie darmowych narzędzi

### Pomysł A — „Warsztat strategii" w GitHub Actions (równolegle)

`.github/workflows/backtest.yml`: **matrix 6 strategii × 2 seedy = 12
równoległych backtestów** na darmowych runnerach Ubuntu; każdy job wypuszcza
JSON + raport HTML jako artefakt; job `summary` skleja tabelę
(Sharpe/Sortino/maxDD/kill) do podsumowania runa. Zero własnej infrastruktury
— GitHub pełni rolę Prefecta (harmonogram, retry, artefakty, logi).

Jak rozszerzać: dodać do matrix `timeframe` (1m/5m/15m) albo parametry
strategii (`include:` w matrix), limit czasu i koszt = 0 zł.

### Pomysł B — „Obserwatorium" na cronie (realne dane, papierowe zlecenia)

`.github/workflows/desk-live.yml` (co 30 min): CCXT pobiera publiczne OHLCV
BTC/USDT (fallback: binance→bybit→okx→gate→kucoin, bez kluczy API), desk
liczy sygnały + risk na ostatnich 1500 świecach, generuje raport HTML, a
**Playwright (chromium w Actions = „wbudowana przeglądarka") robi screenshot
pulpitu na żywo**. Artefakty `desk-live-<nr>` tworzą historię obserwatorium;
tabela metryk w podsumowaniu joba.

### Pomysł B2 — Darmowy hosting: GitHub Pages + statyczny replay

`.github/workflows/dashboard-pages.yml` (co godzinę + ręcznie):
`desk/export_static.py` wbija CAŁĄ sesję desku (świece, decyzje, fill-e,
equity, risk) do jednego self-contained `index.html`, a JS w nim odtwarza
sesję bar po barze z kontrolkami **play / pauza / prędkość 1–10×** —
„jak na żywo", bez serwera. Źródło danych: CCXT (realny BTC/USDT), fallback
syntetyki. Strona: **https://peteraangelic-pixel.github.io/quantlab/**.

Wersja serwerowa (WebSocket, prawdziwe „na żywo") działa lokalnie:
`quantlab-desk run --port 8000`.

Uwaga uczciwa: w piaskownicy deweloperskiej API giełd są zablokowane (sieć
tylko do GitHub/npm/pypi) — ścieżka CCXT przetestowana jest logicznie i z
fallbackiem; w Actions internet jest otwarty i działa.

### Pomysł C — „Biurko AI" przez FastMCP (human-in-the-loop)

`quantlab-desk mcp` stawia serwer MCP (FastMCP), z którego agent AI może:
podać status (`desk_status`), metryki (`desk_metrics`), ostatnie decyzje,
świece, uruchomić **deterministyczny backtest** (`desk_backtest`), ustawić
limity (`desk_set_risk`), nacisnąć kill switch (`desk_kill`) i zapytać
`desk_explain` o granice systemu. Celowo **nie ma** narzędzia „wyślij
zlecenie na giełdę" — AI może obserwować i proponować, RiskManager + PaperBroker
egzekwują. To jest dokładnie rola FastMCP z posta („ręce"), ale z bezpiecznikiem
z `docs/DECISIONS.md`.

## 5. Czego tu świadomie NIE ma

- **Live execution** — PaperBroker/MakerBroker tylko; włączenie Freqtrade w
  trybie dry-run/live to Etap 5 ROADMAP (po walk-forward i paper kilku tygodni).
- **„Szybkiego zarabiania"** — posty z X obiecują tysiące procent; cytowane
  tam liczby nie są weryfikowalne (patrz `docs/DECISIONS.md`). Desk służy do
  badania strategii na realnych kosztach (spread/poślizg/prowizja), a metryki
  liczone są uczciwie (Sharpe z per-bar returns, DD od szczytu).
- **Sekretów w repo** — `.gitignore` wyklucza konfigi brokera i `data/`.

## 6. HF Microstructure Lab — częstotliwość, koszty i uczenie się

Odpowiedź na pytanie „tysiące mikro-transakcji = duże zyski?": **tylko gdy
egzekucja jest tania**. Liczby (round-trip × 25% kapitału × transakcje/dzień):

| Transakcji/dzień | 0.20% (spot taker) | 0.04% (futures maker) |
|---|---|---|
| 50 | drag 2.5% /dzień | 0.5% |
| 200 | **drag 10% /dzień** | 2.0% |

Własny backtest tej samej strategii: koszty **766 USD przy takerze 0.1%
vs 171 USD przy makerze 0.02%**. Dlatego HF Lab jest **maker-only**.

Trzy moduły (testy: `research/tests/test_hflab.py`, 12 testów):

### 6a. `desk/maker.py` — MakerBroker + Binance Testnet

- zlecenie limit kolejkowane na zamknięciu świecy, fill TYLKO gdy następna
  świeca przebije limit (model bez kolejki księgi — minusowy, uczciwy),
- fee maker 0.02% (taker 0.1% tylko przy kill-switch flatten — redukcja
  ryzyka nie może czekać na fill),
- TTL: niewypełnione zlecenie wygasa po n świecach,
- `TestnetClient` — prawdziwe zlecenia DEMO na Binance Spot Testnet
  (`set_sandbox_mode(True)`, klucze z env `BINANCE_TESTNET_KEY/_SECRET`;
  bez kluczy → jasny błąd i paper MakerBroker).

### 6b. `desk/microstructure.py` — OFI i cechy księgi

`OFI = (Q_bid − Q_ask)/(Q_bid + Q_ask)` (formuła z artykułu @Naiivy9) plus
spread w bp, intensywność handlu — wszystko per-bucket na tickach w formacie
recordera. Strategia `ofi_mean_reversion`: skrajny order flow → pozycja
przeciwna. Cechy czytane z mapy ts_ms, więc desk widzi zwykłą strategię wagi.

### 6c. `desk/learning.py` — pętla uczenia się (protokół DECISIONS.md w kodzie)

- **walk-forward expanding**: parametry z treningu, metryki OOS na oknie
  testowym; okno przesuwa się do przodu,
- **deflated Sharpe** (Bailey & López de Prado): korekta o liczbę prób,
  skośność i kurtozę; akceptacja konfiguracji **tylko DSR ≥ 0.95**,
- **rejestr eksperymentów** (JSONL) + `retrain()` → `best_config.json`,
- workflow `hflab.yml` robi to NOCNIE na realnych danych (CCXT) i zostawia
  artefakt z historią.

Wynik demonstracyjny (dane syntetyczne, 60k ticków): OOS PnL +644 przy
maker-fee, ale **DSR = 0.38 → accepted=False** — protokół odrzuca strategię,
której edge nie jest statystycznie pewny. Tak ma wyglądać dyscyplina.

Uruchomienie:

```bash
quantlab-desk hflab --ticks 60000 --folds 4 --enters 0.3,0.4,0.5,0.6,0.7
```

### 6d. `desk/memory_gate.py` — pamięć strat mówi tylko NIE (@0xGull)

Każdy stratny round-trip desku → rekord JSONL: `pattern` (deterministyczna
klasyfikacja z FAKTÓW WEJŚCIA: chase_vertical_run, catch_falling_knife,
short_blowoff_top, squeeze_false_break, volume_spike_noise, generic),
fakty (roc3/rsi/atr_pct/bb_bw/vol_ratio; brak danych = None, nigdy zero),
wynik USD, lekcja. Pattern **uzbraja się po min strat**; brama na nowych
wejściach: match_score ≥80 → SKIP, 60–79 → WATCH (przepuszczone, size bez
zmian), <60 → clear. Pamięć NIGDY nie zmienia rozmiaru — może tylko
zablokować. Skipi logowane osobno → `audit_skips()` liczy (bez look-ahead),
ile skipów uratowało kapitał (dumped), ile było fałszywych (up);
miss_rate > 20% = pamięć zbyt luźna. To jest nasza wersja „611 strat
47 botów" + niedzielnego audytu z artykułu @0xGull (przeniesione z pump.fun
na nasze świecowe patterny).

### 6e. Wdrożenia z analizy postów 2026-12-30 (lista 7-punktowa — gotowa)

| # | Punkt | Moduł / narzędzie |
|---|---|---|
| 1 | memory gate (pamięć = tylko NIE) | `memory_gate.py` (§6d) |
| 2 | niedzielny audyt skipów (dumped/flat/up) | `memory_gate.audit_skips` |
| 3 | trailing-stop + gap-fade (@evanmori) | `signals.trail_stop`, `signals.gap_fade` — matrix CI 8 strategii × 2 seedy |
| 4 | ticket-ID approval (@HyperGrok Ask-first) | `approvals.py` + MCP `desk_request_approval` / `desk_approve` (§6b) |
| 5 | filtry volume + trend w composite_vote (@TheoShipsIt, bez dźwigni) | `signals.composite_vote(min_vol_ratio=…, trend_filter=True)` — BTC-filter to proxy EMA; pełny cross-market: `crossmarket.py` |
| 6 | symulator 5-min UP/DOWN BTC — paper only (@ZJPG123) | `fivemin.py` + CLI `quantlab-desk fivemin` |
| 7 | tradememory-protocol jako opcjonalny plugin MCP (mnemox-ai) | `tradememory.py` — eksport rekordów + łańcuch SHA-256; realny serwer poza repo (uvx/npx) |

Uwagi uczciwości:
- **fivemin**: ceny udziału są heurystyką (brak replay CLOB) — badamy
  SELEKCJĘ okien, nie realny PnL; rozliczenie TWAP 60 s spłaszcza końcówkę;
  `live=True` podnosi ValueError (Polymarket wykluczony w PL).
- **approvals**: LLM może tylko PROSIĆ o ticket; zatwierdza człowiek
  poza czatem; ticket działa dokładnie raz i wygasa (TTL 10 min);
  `desk_kill` bez ticketu (redukcja ryzyka nie czeka na biurokrację).
- **trail/gap-fade**: hipotezy do walidacji walk-forward + DSR, nie reguły.
