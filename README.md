# quantlab — AI Trading Research Platform

Platforma badawcza do odkrywania strategii tradingowych na danych z cTrader
(Pepperstone). Nie jest to „cBot z RSI" — to trzywarstwowy system:

| Warstwa | Technologia | Rola |
|---|---|---|
| 1. Silnik | Rust | dane real-time (Open API), zapis ticków do Parquet, docelowo execution + risk |
| 2. Badania | Python | feature engineering, ML/ewolucja, backtesting, walidacja anty-overfitting |
| 3. Kontekst | LLM (lokalny) | newsy, kalendarz makro, generowanie hipotez — nigdy decyzje BUY/SELL |

Zasada nadrzędna: **najpierw dane i uczciwa walidacja, potem modele, na końcu handel.**
Szczegóły decyzji architektonicznych: [docs/DECISIONS.md](docs/DECISIONS.md).
Plan etapów: [docs/ROADMAP.md](docs/ROADMAP.md).

## Struktura

```
proto/            definicje protobuf cTrader Open API (Spotware, Apache-2.0)
crates/ctrader    biblioteka: TLS, framing, autoryzacja, subskrypcja spotów
crates/fix        klient FIX (sesje QUOTE i TRADE) — działa bez KYC
crates/recorder   binarka: nagrywa ticki do Parquet (rotacja co godzinę); bin/backfill (trendbary Open API)
crates/trader     CLI zleceń przez FIX TRADE (harness testowy wykonania)
crates/runner     agenci NA ŻYWO przez Open API (kanoniczny silnik): trend + arena LLM
config/           recorder.example.toml → skopiuj jako recorder.toml (gitignored)
ops/              autostart recordera + synchronizacja NTP + procedury (README)
docs/             DECISIONS.md (decyzje + WERDYKTY empiryczne), ROADMAP.md
research/         środowisko Python (polars, pandas, lightgbm, statsmodels, …)
  quantlab_research/  backtest, arena, features, sanity, crossmarket, events,
                      textfeatures, deflated_sharpe, reselection, vol_windows,
                      instrument_ranking, run_stage2_verdict, reward_training, …
  tests/              pytest (>100 testów)
  data_cache/         snapshoty FRED (zacommitowane — powtarzalność offline)
  data/events/        daty FOMC/CPI; data/history/ — H1 6 symboli 2015–2026
data/             surowe ticki z recordera (gitignored)
```

## Szybki start (Etap 0 — zbieranie danych)

Najkrótsza droga: **FIX QUOTE** — nie wymaga zatwierdzenia aplikacji KYC.

1. `copy config\recorder.example.toml config\recorder.toml`.
2. W cTrader desktop: Settings → FIX API → *price connection* — przepisz
   host i SenderCompID do sekcji `[fix]`, wpisz hasło konta demo.
   (Alternatywa `source = "openapi"`: wymaga aplikacji zatwierdzonej na
   <https://openapi.ctrader.com> i tokenu OAuth.)
3. Build i start:

   ```powershell
   cargo build --release
   .\target\release\recorder.exe config\recorder.toml
   ```

4. Ticki lecą do `data/ticks/ticks-YYYYMMDD-HH.parquet`. Odczyt w Pythonie:

   ```python
   import polars as pl
   df = pl.read_parquet("data/ticks/*.parquet")
   ```

Recorder trzyma połączenie (heartbeat co 25 s), po `Ctrl+C` domyka plik.
Ceny: kolumny `bid`/`ask` to float (raw/100000); `bid_raw`/`ask_raw` to
oryginalne wartości uint64 — do obliczeń bez utraty precyzji.

5. Kontrola jakości danych (uruchamiaj po sesji nagrywania):

   ```
   python -m quantlab_research.sanity data/ticks
   ```

Produkcyjnie recorder nie powinien być procesem odpalanym ręcznie — patrz
[ops/README.md](ops/README.md): autostart po restarcie/awarii (Harmonogram
zadań) i trwała synchronizacja zegara (dryf ~90 ms/h psuje `event_ts`).

## GitHub / CI

Repo: <https://github.com/peteraangelic-pixel/quantlab> (prywatne).

- `ci.yml` — dwa joby na każdy push/PR: `rust` (build + `cargo test`, artefakt
  `recorder` na Linuksa) i `python` (`pip install -e ./research[dev]` +
  `pytest research/tests`).
- `backtest.yml` — szkielet równoległych backtestów (matrix per zestaw
  parametrów); nieaktywny — do wykorzystania przy masowych ewaluacjach
  (Etap 4). Backtester istnieje od Etapu 1 (`research/quantlab_research/`).

Uruchamianie testów lokalnie: **z katalogu repo**, po `pip install -e
"./research[dev]"`. Bez editable install `pytest research/tests` wysypie się
na `ModuleNotFoundError: quantlab_research` — to artefakt ścieżek, nie bug.

Uwaga: sekrety brokera (`config/recorder.toml`) i dane (`data/`) są w
`.gitignore` — nigdy nie trafiają na GitHub. Do CI potrzebującego dostępu
do API używaj GitHub Secrets, nie plików w repo.

## Wymagania toolchain (Windows)

- Rust (toolchain `x86_64-pc-windows-gnu`) + MinGW-w64
  (`winget install BrechtSanders.WinLibs.POSIX.UCRT`) — dostarcza `gcc`/`dlltool`.
- `protoc` NIE jest wymagany systemowo (vendored w build.rs).
- Python ≥ 3.11 dla `research/`.
