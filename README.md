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
crates/recorder   binarka: nagrywa ticki wybranych symboli do Parquet (rotacja co godzinę)
config/           recorder.example.toml → skopiuj jako recorder.toml (gitignored)
research/         środowisko Python (polars, lightgbm, …)
data/             surowe ticki (gitignored)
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

Recorder trzyma połączenie (heartbeat co 10 s), po `Ctrl+C` domyka plik.
Ceny: kolumny `bid`/`ask` to float (raw/100000); `bid_raw`/`ask_raw` to
oryginalne wartości uint64 — do obliczeń bez utraty precyzji.

## GitHub / CI

Repo: <https://github.com/peteraangelic-pixel/quantlab> (prywatne).

- `ci.yml` — build + testy Rust na każdy push/PR; artefakt `recorder` (Linux).
- `backtest.yml` — szkielet równoległych backtestów (matrix per zestaw
  parametrów); aktywny od Etapu 4, gdy powstanie backtester.

Uwaga: sekrety brokera (`config/recorder.toml`) i dane (`data/`) są w
`.gitignore` — nigdy nie trafiają na GitHub. Do CI potrzebującego dostępu
do API używaj GitHub Secrets, nie plików w repo.

## Wymagania toolchain (Windows)

- Rust (toolchain `x86_64-pc-windows-gnu`) + MinGW-w64
  (`winget install BrechtSanders.WinLibs.POSIX.UCRT`) — dostarcza `gcc`/`dlltool`.
- `protoc` NIE jest wymagany systemowo (vendored w build.rs).
- Python ≥ 3.11 dla `research/`.
