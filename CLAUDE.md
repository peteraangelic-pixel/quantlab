# CLAUDE.md — instrukcje dla sesji Claude Code

Platforma badawcza AI-trading (Rust: dane real-time, Python: badania,
LLM offline: kontekst). Ogólny opis i struktura: `README.md`.

## Źródła prawdy — czytaj PRZED proponowaniem czegokolwiek

- `docs/DECISIONS.md` — decyzje architektoniczne i **„Werdykty empiryczne"**:
  pomysły już obalone liczbami (AI-trener, ranking best-of-N, makro jako
  prognoza). **Nie wracamy do nich bez nowego źródła sygnału.**
- `docs/ROADMAP.md` — etapy z kryteriami wyjścia; nie przeskakujemy etapów.
- `ops/README.md` — procedury operacyjne recordera (zegar, autostart, sanity).

## Komendy

```powershell
# Rust — NAJPIERW dopisz PATH do MinGW, inaczej "dlltool: program not found":
$env:Path = "C:\Users\Vizua\AppData\Local\Microsoft\WinGet\Packages\BrechtSanders.WinLibs.POSIX.UCRT_Microsoft.Winget.Source_8wekyb3d8bbwe\mingw64\bin;$env:Path"
cargo build --release      # toolchain: stable-x86_64-pc-windows-gnu
cargo test

# Python — venv w research/.venv głównego checkoutu:
# (w worktree ustaw PYTHONPATH na <worktree>\research zamiast instalacji -e)
$env:PYTHONIOENCODING = "utf-8"
& C:\Users\Vizua\quantlab\research\.venv\Scripts\python.exe -m pytest research/tests   # z korzenia repo!
& C:\Users\Vizua\quantlab\research\.venv\Scripts\python.exe -m quantlab_research.sanity C:\Users\Vizua\quantlab\data\ticks
```

- TLS w crate'ach: rustls z feature `ring` (nie aws-lc-rs — wymaga NASM).
- `pytest research/tests` działa tylko z korzenia repo po `pip install -e
  "./research[dev]"` (albo z PYTHONPATH jak wyżej) — inaczej
  `ModuleNotFoundError: quantlab_research`.
- PowerShell 5.1 psuje UTF-8: NIE edytuj plików repo przez
  `Get-Content|Set-Content` (mojibake + BOM); używaj bash/`git show`/Write.
  Python: ustaw `PYTHONUTF8=1`, inaczej `print("→")` wywala się na cp1250.
- W sesji agenta `%TEMP%` bywa poza sandboxem i 18 testów pada na
  `PermissionError: [WinError 5] ... pytest-of-Vizua`. To nie jest błąd repo —
  ustaw `PYTEST_DEBUG_TEMPROOT` na katalog scratchpada sesji.
- CI wymusza `cargo fmt --all --check` i `cargo clippy -D warnings`; przed
  pushem uruchom oba lokalnie (formatowanie osobnym commitem, nie w commicie
  merytorycznym).

## Trading na demo (crates/trader — FIX TRADE) i Open API

- `trader <config> positions|open|close|reconcile|smoke` — zlecenia market
  na koncie demo (port 5212). Kontrakt bezpieczeństwa: nagłówek
  `crates/trader/src/main.rs` + `ops/README.md` §5. Najważniejsze:
  **po timeoucie zlecenia NIE ponawiaj — najpierw `reconcile`** (35=H);
  kill-switch = plik `ops/KILL_SWITCH`; audyt `data/trader_audit.jsonl`
  (nie kasować). Limity są SZEROKIE celowo (decyzja użytkownika:
  demo = poligon odwagi; zaostrzamy dopiero przy koncie realnym) —
  konfiguracja w `[trader]` w configu.
- Jednostki tagu 38 = jednostki bazowe (1 = 1 oz XAUUSD = 0.01 lota),
  NIE loty — zweryfikowane na żywo.
- **Open API działa** (tokeny sandbox w `config/recorder.toml`, gitignored).
  `ctidTraderAccountId` ≠ login FIX: login 4249985 → ctid **47094101**;
  każda warstwa Open API robi discovery przez
  `ProtoOAGetAccountListByAccessTokenReq` (wzór:
  `crates/ctrader/examples/auth_check.rs`). Kanoniczne wykonanie = Open API,
  FIX TRADE = harness (DECISIONS.md).
- NIGDY drugiej sesji FIX QUOTE (wykopie recordera) — ceny dla botów
  bierz ze spotów Open API albo z broadcastu recordera.
- LLM (LM Studio :1234, `~\.lmstudio\bin\lms.exe`) nie podejmuje decyzji
  handlowych — tylko raporty/klasyfikacja. Szybki model: gemma-3-4b
  (~3 s/odpowiedź); rodziny qwen3.x/gemma-4 myślą niewyłączalnie (15–116 s).
  Ładuj JEDEN model naraz (8 GB VRAM). Zamknięcie ikonki LM Studio zabija
  serwer — podnoś przez `lms server start` (headless).

## Dane i recorder — zasady twarde

- Ticki żyją TYLKO w głównym checkoucie: `C:\Users\Vizua\quantlab\data\ticks`
  (gitignored; worktree ich nie ma). Sekrety: `config/recorder.toml` (gitignored).
- Recordera posiada wyłącznie zadanie Harmonogramu **QuantlabRecorder**
  (samoleczące, wyzwalacz co 5 min). Ma działać dokładnie 1 proces, bez okna.
- **Nigdy `Stop-Process -Force`** na recorderze — zostawia `.partial` bez
  stopki. Od 2026-07-25 recorder zamyka plik co 5 min (`ticks-…-<sesja>-<część>`),
  więc twardy kill kosztuje minuty, nie godzinę; osierocone `.partial` ląduje
  jako `.partial.orphan` i `sanity` je zgłasza. Zatrzymanie dalej:
  `Stop-ScheduledTask`.
- Przebudowa recordera: Windows blokuje działający `.exe` — buduj w worktree,
  podmieniaj i restartuj **tuż po rotacji pełnej godziny UTC** (minimalizuje
  stratę ticków), potem `Start-ScheduledTask QuantlabRecorder`.
- Po każdej zmianie przy potoku danych: `sanity` (kod wyjścia 0/1/2 = bramka).
  Znane, zdiagnozowane sygnały demo-feedu: XTIUSD nie streamuje, EURUSD
  spread 0 — patrz `ops/README.md` §4; nie „naprawiaj" ich w recorderze.

## Konwencje pracy

- Pracuj w worktree (`.claude/worktrees/`); każdy krok = osobny PR z testami;
  merge według własnego uznania (zgoda ogólna użytkownika z 2026-07-17:
  „sam merguj to, co uznasz za stosowne"). Nigdy push na master bezpośrednio.
- Wyniki eksperymentów → `research/experiments.jsonl`: hipoteza PRZED testem,
  wynik po. Każdy wynik raportowany PO kosztach; protokół anty-overfitting
  z `docs/DECISIONS.md` obowiązuje każdą metodę.
- **`arena/` to katalog użytkownika — nie ruszaj.**
- CI (GitHub Actions) nie ma danych tickowych — joby wymagające ticków
  uruchamiaj lokalnie, nie w CI.
- Odpowiadaj po polsku; kod, identyfikatory i komunikaty commitów bez zmian
  konwencji repo (prefiksy typu `ops:`, `docs:`, `feat:`).
