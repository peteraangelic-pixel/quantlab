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
- restart po awarii (co 1 min, do 999 prób),
- katalog roboczy = katalog repo (żeby `config\recorder.toml` i `data\ticks`
  były we właściwym miejscu),
- działa na koncie bieżącego użytkownika.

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

**Ważne przy hard‑killu:** recorder rotuje plik godzinowy i dopisuje footer
przy zamknięciu. Twarde ubicie procesu zostawia `.partial` bez footera —
dane tej godziny przepadają. `Stop-ScheduledTask` wysyła sygnał zakończenia;
jeśli recorder nie obsługuje go łagodnie, ostatnia godzina może być niepełna.

---

## 3. Kontrola jakości (sanity)

Po każdej dłuższej sesji nagrywania (albo z crona):

```
python -m quantlab_research.sanity data/ticks
```

Raportuje per symbol: liczbę ticków, spread (mediana/p95), największą lukę,
liczbę pełnych godzin; oraz zdrowie zegara. Kod wyjścia: `0` czysto,
`1` ostrzeżenia, `2` błąd (np. niedodatni spread). Nadaje się do bramki.

Znane sygnały do pilnowania (stan 2026‑07‑15):

- **XTIUSD** potrafi zamrzeć na 1 ticku — subskrypcja FIX nie streamuje
  ropy; do zbadania nazwa symbolu / kanał u brokera.
- **EURUSD** na demo‑feedzie ma ~70% ticków z zerowym spreadem (bid==ask);
  nie licz kosztów EURUSD z surowego spreadu tego feedu.
