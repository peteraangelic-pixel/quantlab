# Operacje — zabezpieczenie potoku danych (Warstwa 1)

Recorder to zwykły proces. Żeby ticki nie przepadały, musi: (1) wstawać sam
po restarcie/awarii maszyny i (2) stemplować je dokładnym czasem. Ten
katalog zawiera skrypty i procedury do obu rzeczy plus narzędzie kontroli
jakości.

Wszystkie skrypty `.ps1` wymagają **PowerShell uruchomionego jako
administrator** (rejestrują usługę / zadanie systemowe). Odmawiają startu
bez podniesionych uprawnień.

---

## 1. Synchronizacja zegara (NTP) — priorytet

### Dlaczego to krytyczne

Recorder stempluje każdy tick `recv_ts_ms` (nasz zegar) obok `event_ts_ms`
(SendingTime brokera z FIX). Różnica to potencjalna cecha (latencja), a przy
łączeniu strumieni z różnych źródeł — warunek poprawności. **Zmierzony dryf
tej maszyny: ~90 ms/godzinę = ~2,15 s/dobę**, monotoniczny i liniowy
(dopasowanie na 15 h nagrań XAUUSD, 2026‑07‑15).

Jednorazowa ręczna synchronizacja **nie wystarcza**: dane z 2026‑07‑15
pokazują skok offsetu do −17 ms po ręcznej korekcie o ~06:00 UTC, a potem
powrót do −1,24 s przez kolejne 14 h. Odtwórz to w każdej chwili:

```
python -m quantlab_research.sanity data/ticks
```

(sekcja „ZDROWIE ZEGARA" pokazuje offset per godzina i tempo dryfu).

### Poprawka: usługa w32time z częstym odpytywaniem

Usługa `w32time` na tej maszynie jest **zatrzymana** — stąd brak podtrzymania.
Skrypt `enable-time-sync.ps1`:

- ustawia źródło NTP (`time.google.com,pool.ntp.org`),
- ustawia `SpecialPollInterval = 900 s` (15 min) — przy dryfie 90 ms/h zegar
  nie odjedzie dalej niż ~22 ms między synchronizacjami,
- pozwala na korektę dużych przesunięć (`MaxPosPhaseCorrection` /
  `MaxNegPhaseCorrection`),
- ustawia start usługi na automatyczny i wymusza pierwszą resynchronizację.

```powershell
# PowerShell jako administrator, z katalogu repo:
./ops/enable-time-sync.ps1
```

Weryfikacja po chwili: `w32tm /query /status` (Source powinno wskazywać
serwer NTP, „Last Successful Sync Time" niedawny) oraz ponowny przebieg
`sanity` — offset ostatniej godziny powinien zmaleć do dziesiątek ms.

### Uwaga interpretacyjna dla badań

Dopóki dryf nie jest opanowany, **nie używaj `recv_ts - event_ts` jako cechy
latencji** — mierzy głównie błąd naszego zegara, nie warunki rynku. Po
włączeniu usługi resztkowy offset (kilka–kilkadziesiąt ms) będzie już
mieszanką latencji sieci i zegara brokera.

---

## 2. Autostart recordera (Harmonogram zadań)

`install-recorder-task.ps1` rejestruje zadanie **QuantlabRecorder**:

- start przy uruchomieniu systemu (trigger AtStartup),
- **wyzwalacz powtarzalny co 5 min** — wskrzesza recordera po KAŻDYM wyjściu,
  z polityką `IgnoreNew` (nie dubluje procesu, gdy ten żyje),
- restart po awarii (co 1 min, do 999 prób) — działa tylko przy kodzie ≠ 0,
- katalog roboczy = katalog repo (żeby `config\recorder.toml` i `data\ticks`
  były we właściwym miejscu),
- działa na koncie bieżącego użytkownika.

### Incydent 2026-07-16: 15 h utraconych danych (dlaczego wyzwalacz co 5 min)

O **00:14 UTC broker zerwał sesję FIX** (`os error 10054` — połączenie
zamknięte przez zdalnego hosta; rutynowy reset). Recorder **nie ma logiki
ponownego łączenia**: zalogował błąd, domknął plik i wyszedł **z kodem 0**.
Nic go nie wskrzesiło przez 15 h.

Dlaczego pierwotna konfiguracja nie pomogła — dwa niezależne powody:

1. `-RestartCount` w Harmonogramie reaguje na **niepowodzenie** zadania.
   Wyjście z kodem 0 to dla Harmonogramu **sukces** — restartu nie będzie.
2. Jedyny wyzwalacz to był `AtStartup` — czekałby na reboot maszyny.

Stąd wyzwalacz powtarzalny: łapie **dowolną** przyczynę wyjścia (kod 0 czy
nie) w ≤ 5 min. Weryfikacja po wdrożeniu: po odpaleniu powtórzenia przy
żywym procesie zadanie zwraca `LastTaskResult = 2147946720` (0x800710E0)
i **nie** startuje drugiej instancji — dokładnie to, o co chodzi.

**Właściwa naprawa (wdrożona):** `crates/recorder/src/fix_source.rs` ma
pętlę reconnect z backoffem wykładniczym (1 s → cap 60 s, reset po ≥ 60 s
zdrowej sesji). Zerwane połączenie, logout serwera i cisza na łączu > 90 s
(martwe TCP — proces „żywy" dla Harmonogramu, więc wyzwalacz by nie pomógł)
kończą tylko SESJĘ, nie proces; `TickSink` przeżywa reconnect, więc plik
bieżącej godziny nie przepada. Fatalne pozostają (kod ≠ 0 → restart robi
Harmonogram): odrzucony logon zanim jakakolwiek sesja się powiodła (złe
hasło), błędna konfiguracja symboli, błędy zapisu na dysk. Wyzwalacz co
5 min zostaje jako siatka bezpieczeństwa na awarie samego procesu.

### Trwałość zapisu: części co 5 min (od 2026-07-25)

Recorder zamyka plik (footer + zdjęcie `.partial`) **co 5 minut**, nie tylko
na granicy godziny — nazwy to teraz `ticks-YYYYMMDD-HH-<sesja>-<część>.parquet`.
Górna granica danych traconych przy twardym ubiciu procesu spadła z ~godziny
do ~5 minut. Czytniki nic o tym nie wiedzą (dalej globują `ticks-*.parquet`).

Osierocone `.partial` z ubitych sesji recorder przy starcie odsuwa na
`.partial.orphan` — nie kasuje, bo to dowód straty; `sanity` je liczy i
zgłasza jako ostrzeżenie. Znalezione 2026-07-25 sieroty (6 plików, ~2,6 MB,
m.in. cała godzina 14 UTC z 17.07) są **nie do odzyskania** — Parquet bez
footera nie ma indeksu row-groupów.

Poniższa procedura zostaje jako higiena (5 minut też szkoda), ale nie jest
już różnicą między „godzina danych" a „nic".

### Procedura wdrożenia nowej binarki (lekcja z 2026-07-17)

Rotacja pliku była **leniwa**: stary plik zamykał się dopiero przy pierwszym
ticku po pełnej godzinie (obserwowane ~40 s po). Wdrożenie 2026-07-17
zatrzymało recordera o 15:00:35 UTC — sekundy PRZED rotacją — i plik godziny
14 został jako `.partial` bez stopki (godzina stracona; `Stop-ScheduledTask`
dla procesu S4U bez konsoli to w praktyce twardy kill).
Dlatego przed zatrzymaniem **poczekaj, aż plik poprzedniej godziny zmieni
rozszerzenie z `.partial` na `.parquet`** — dopiero wtedy w `.partial` jest
tylko kilkadziesiąt sekund bieżącej godziny:

```powershell
# tuż po pełnej godzinie UTC; pętla czeka na faktyczną rotację
while (Get-ChildItem data\ticks -Filter "*-$((Get-Date).ToUniversalTime().AddHours(-1).ToString('yyyyMMdd-HH'))-*.partial") { Start-Sleep 5 }
Stop-ScheduledTask -TaskName QuantlabRecorder
# ...podmiana target\release\recorder.exe...
Start-ScheduledTask -TaskName QuantlabRecorder
```

Uwaga na weryfikację po starcie: rozmiar otwartego `.partial` w listingu
katalogu NTFS bywa nieodświeżony (pokazuje 0 B mimo zapisów) — realny
rozmiar sprawdzisz przez `[System.IO.File]::Open(...).Length` albo po
prostu połączeniem TCP procesu (`Get-NetTCPConnection -OwningProcess`).

### Zasada: jeden właściciel procesu

Zadanie ma być **jedynym** właścicielem recordera. Ręcznie uruchomiona
instancja + zadanie = dwie sesje piszące do `data\ticks` (duplikaty).
Przed `Start-ScheduledTask` zatrzymaj ręczne instancje.

**Zatrzymuj łagodnie.** `Stop-Process -Force` to twardy kill: zostawia
`.partial` bez stopki, a dane tej godziny **przepadają** (potwierdzone
2026-07-16 — tak zgubiono 2 h ticków przy przekazywaniu własności zadaniu).

```powershell
# PowerShell jako administrator, z katalogu repo:
./ops/install-recorder-task.ps1
```

Zarządzanie:

```powershell
Start-ScheduledTask   -TaskName QuantlabRecorder   # ręczny start
Stop-ScheduledTask    -TaskName QuantlabRecorder   # zatrzymanie
Get-ScheduledTask     -TaskName QuantlabRecorder | Get-ScheduledTaskInfo
Unregister-ScheduledTask -TaskName QuantlabRecorder -Confirm:$false  # usunięcie
```

**Ważne przy hard‑killu:** recorder dopisuje footer przy zamknięciu części.
Twarde ubicie procesu zostawia `.partial` bez footera — te ticki przepadają.
Od 2026-07-25 części zamykają się co 5 min, więc strata to minuty, nie
godzina, ale `Stop-ScheduledTask` (sygnał zakończenia) dalej jest właściwym
sposobem: domyka bieżącą część do zera strat.

---

## 3. Kontrola jakości (sanity)

Po każdej dłuższej sesji nagrywania (albo z crona):

```
python -m quantlab_research.sanity data/ticks
```

Raportuje per symbol: liczbę ticków, spread (mediana/p95), największą lukę,
liczbę pełnych godzin; oraz zdrowie zegara (offset per godzina + tempo
dryfu). Kod wyjścia: `0` czysto, `1` ostrzeżenia, `2` błąd — nadaje się
do bramki w cronie.

Detektory i ich progi:

- **luka** > 30 s przy otwartym rynku (przerwy > 1 h traktujemy jako
  spodziewane zamknięcie — nie flagujemy),
- **zamrożony symbol** — ostatni tick > 4 h przed końcem zbioru. Próg jest
  powyżej dziennej przerwy metali (złoto stoi ~1 h od 21:00 UTC), a poniżej
  martwego symbolu (XTIUSD ~23 h). Uwaga: uruchomiony przez weekend oflaguje
  legalnie zamknięte FX/metale/indeksy (crypto trzyma koniec zbioru świeży).
- **prawie brak danych** — < 1% mediany ticków (odporne na przerwy),
- **spread**: zerowy → ostrzeżenie (zablokowana książka, feed demo),
  ujemny → błąd (skrzyżowana książka, ask < bid),
- **zegar**: |offset| > 500 ms lub dryf > 30 ms/h → ostrzeżenie.

Znane sygnały tego demo-feedu (XTIUSD zamrożony, EURUSD zerowe spready) są
zdiagnozowane w §4 — sanity wykrywa je automatycznie.

---

## 4. Diagnoza feedu FIX (2026‑07‑16)

Śledztwo nad dwoma sygnałami z sanity. **Wniosek: żaden nie jest bugiem
recordera** — feed jest zapisywany wiernie.

### XTIUSD zamrożony (1 tick w 23 h)

Symbol `XTIUSD` (id 99) jest poprawnie zsubskrybowany i dostał jeden
snapshot W na starcie sesji (seq=9, 71.61/71.66), po czym demo‑feed nie
przysłał ani jednego incrementala X. To **wybór symbolu**, nie błąd:
demo QUOTE po prostu nie streamuje tego wariantu ropy.

W `data/ticks/fix_symbols.tsv` jest wiele wariantów ropy — kandydaci do
swapu: `SpotCrude` (250), `Crude-F` (2550), `WTOIL-PERP` (7317).

**Procedura swapu (bez ryzyka dla działającej sesji):** druga sesja QUOTE
mogłaby rozłączyć recordera, więc NIE próbkujemy na żywo. Zamiast tego przy
najbliższym restarcie dopisz kandydatów obok XTIUSD w `config/recorder.toml`:

```toml
symbols = ["XAUUSD", "EURUSD", "USDJPY", "US500", "NAS100", "BTCUSD",
           "XTIUSD", "SpotCrude", "Crude-F", "WTOIL-PERP"]
```

Po godzinie nagrywania `python -m quantlab_research.sanity data/ticks` pokaże,
który wariant faktycznie płynie (nie jest „zamrożony"/„ubogi"). Zostaw ten
jeden, usuń resztę. (Restart wykonuje zadanie `QuantlabRecorder` po reboocie
albo `Start-ScheduledTask` po zatrzymaniu ręcznej instancji.)

### EURUSD zerowy spread (~70% ticków bid==ask)

Każdy tick EURUSD ma OBIE strony (0 nulli); raw ceny to np. 114672/114673 —
spread oscyluje między 0 a 1 punktem (0.00001). To **natywna skala cenowa
cTradera** (PRICE_SCALE = 100000 = 10⁵ = dokładnie 5 miejsc), więc recorder
nie traci precyzji. Zerowe spready to syntetyczny pricing demo. Na koncie
realnym znikną. Do tego czasu: **nie licz kosztów EURUSD z surowego spreadu**
(sanity ostrzega). Weryfikacja przy okazji: feed wysyła pełny top‑of‑book
(bid+ask) w każdej wiadomości — 0% wierszy jednostronnych u wszystkich
6 płynących symboli, więc recorder nie potrzebuje utrzymywać książki.

### Łatanie luk w nagraniach (backfill trendbarów Open API)

Gdy recorder ma przerwę (incydent, wdrożenie), lukę łatamy historycznymi
barami M1 z Open API — do OSOBNEGO katalogu (bary ≠ ticki, nie udajemy
schematu tick):

```powershell
# zakres UTC [od, do), symbole z config/recorder.toml:
.\target\release\backfill.exe config/recorder.toml 2026-07-16T01:00 2026-07-16T15:00
# wynik: data/bars_backfill/bars-m1-<od>-<do>.parquet
```

Serwer limituje tempo zapytań o historię — narzędzie ma wbudowany odstęp
600 ms i backoff na `BLOCKED_PAYLOAD_TYPE: rate limited`. XTIUSD zwraca
0 barów (demo nie ma także historii tego wariantu — spójne z §4). Po
backfillu sprawdź pokrycie: liczba barów = minuty zakresu × liczba
płynących symboli.

---

## 5. Trader demo — bezpieczniki operacyjne

`crates/trader` (FIX TRADE, port 5212) ma kontrakt bezpieczeństwa opisany
w nagłówku `crates/trader/src/main.rs`. Operacyjnie najważniejsze:

- **Kill-switch**: `New-Item ops\KILL_SWITCH` blokuje wszystkie OTWARCIA
  (zamknięcia i odczyt działają — kill-switch nie może więzić ryzyka).
  Usunięcie pliku odblokowuje. Ścieżkę nadpisuje zmienna `QL_KILL_SWITCH`.
- **Audyt**: `data\trader_audit.jsonl` — intencja PRZED wysłaniem, każdy
  ExecutionReport, wynik. Nie kasować; to źródło prawdy rekonsyliacji
  i limitu dziennego.
- **Po timeoucie zlecenia NIE PONAWIAĆ** — najpierw
  `trader config\recorder.toml reconcile` (OrderStatusRequest 35=H wyjaśnia
  los każdej niepewnej intencji); dopóki audyt ma niepewne wpisy, otwarcia
  są zablokowane automatycznie.
- Limity globalne w kodzie: ≤ 3 otwarte pozycje, ≤ 20 zleceń/dzień,
  sufity wolumenu per symbol, allowlista host+konto (samo „demo" w nazwie
  hosta NIE wystarcza).

## 6. Cotygodniowy baseline (LOKALNY, nie CI)

Ticki nie są w repo, więc CI nie ma na czym trenować — baseline LightGBM
chodzi lokalnie, w sobotę 10:00 (rynek zamknięty, tydzień danych kompletny):

```powershell
# PowerShell jako administrator, z katalogu repo:
./ops/install-weekly-baseline-task.ps1     # zadanie QuantlabWeeklyBaseline
```

Przebieg (`run-weekly-baseline.ps1`, można odpalić ręcznie bez admina):
bramka `sanity` (kod 2 = twardy błąd danych → stop), potem
`baseline_lgbm` per symbol (XAUUSD, NAS100, US500, USDJPY, BTCUSD;
EURUSD pominięty — spread demo ~0 zakłamuje etykiety, XTIUSD nie
streamuje). Każdy przebieg dopisuje wpis do `research/experiments.jsonl`;
log w `ops/logs/`.
