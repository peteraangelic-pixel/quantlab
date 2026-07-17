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

## Dane i recorder — zasady twarde

- Ticki żyją TYLKO w głównym checkoucie: `C:\Users\Vizua\quantlab\data\ticks`
  (gitignored; worktree ich nie ma). Sekrety: `config/recorder.toml` (gitignored).
- Recordera posiada wyłącznie zadanie Harmonogramu **QuantlabRecorder**
  (samoleczące, wyzwalacz co 5 min). Ma działać dokładnie 1 proces, bez okna.
- **Nigdy `Stop-Process -Force`** na recorderze — zostawia `.partial` bez
  stopki i godzina danych przepada. Zatrzymanie: `Stop-ScheduledTask`.
- Przebudowa recordera: Windows blokuje działający `.exe` — buduj w worktree,
  podmieniaj i restartuj **tuż po rotacji pełnej godziny UTC** (minimalizuje
  stratę ticków), potem `Start-ScheduledTask QuantlabRecorder`.
- Po każdej zmianie przy potoku danych: `sanity` (kod wyjścia 0/1/2 = bramka).
  Znane, zdiagnozowane sygnały demo-feedu: XTIUSD nie streamuje, EURUSD
  spread 0 — patrz `ops/README.md` §4; nie „naprawiaj" ich w recorderze.

## Konwencje pracy

- Pracuj w worktree (`.claude/worktrees/`); każdy krok = osobny PR z testami;
  **merge tylko za zgodą użytkownika**.
- Wyniki eksperymentów → `research/experiments.jsonl`: hipoteza PRZED testem,
  wynik po. Każdy wynik raportowany PO kosztach; protokół anty-overfitting
  z `docs/DECISIONS.md` obowiązuje każdą metodę.
- **`arena/` to katalog użytkownika — nie ruszaj.**
- CI (GitHub Actions) nie ma danych tickowych — joby wymagające ticków
  uruchamiaj lokalnie, nie w CI.
- Odpowiadaj po polsku; kod, identyfikatory i komunikaty commitów bez zmian
  konwencji repo (prefiksy typu `ops:`, `docs:`, `feat:`).
