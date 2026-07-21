# breakout_lab — własny przejrzysty cBot dwukierunkowy (XAUUSD)

Odpowiedź na prośbę: „stwórz bota co najmniej tak dobrego jak Smart_Trade_H4,
który zarabia i na wzrostach, i na spadkach (opcjonalnie scalpuje)". Zbudowany
jako **destylat jedynej właściwości, która przeżyła uczciwe testy tikowe w tym
projekcie**: wejście na wybiciu (kierunek) + wyjście trailingiem (obcinanie
strat, jazda z trendem) — ze zdekodowanego Smart_Trade_H4 (wejście SMC było
zaszyfrowane; skopiować się nie dało, więc wejście to własny Donchian).

## Co to jest

- `engine.py` — uczciwy silnik tikowy (bid+ask). Wejście long na wybiciu
  górnego kanału Donchiana, short na dolnym (**dwukierunkowy**). Wyjście:
  początkowy SL = `sl_atr·ATR`, breakeven po `be_trigger_atr·ATR`, trailing
  `trail_atr·ATR`. Sizing **frakcją ryzyka** (`risk_frac·equity / dystans_SL`)
  z twardym capem. Fille: long po ASK, short po BID, stop realny + slippage;
  margin-gate 1:30/50%; komisja 0.035/oz/side; swap przy trzymaniu przez noc;
  flat-overnight opcjonalny; opcjonalny fade-scalp w reżimie zakresu (ADX).
- `run_lab.py` — przegląd timeframe m1..h4 na TRAIN, OOS, kontrola GBM.
- `QuantlabDualBreakout.cs` — ten sam algorytm jako cBot cTrader (przejrzysty,
  każda linia czytelna — przeciwieństwo zaszyfrowanego Smart_Trade). Guardy
  konta (DailyProfitTarget/TrailingEquityStop/dzienny stop) zapożyczone ze
  Smart_Trade, domyślnie OFF.
- `wyniki/*.json` — surowe wyniki wszystkich biegów.

## ⚠️ Bug, który złapaliśmy (nauka)

Pierwsza wersja miała **look-ahead**: `bars.index` z resample to LEWA krawędź
bara (czas otwarcia), a silnik traktował bar jako zamknięty już w chwili
otwarcia → sygnał korzystał z przyszłego OHLC. Efekt: **100% trafień, 0 strat**
(idealna iluzja). Naprawione: bar dostępny dopiero po prawej krawędzi
(`bar_close_ts = index + tf`). Test regresyjny `test_breakout_lab.py::
test_no_lookahead_entry_after_bar_close` pilnuje, by nie wrócił.

## Wyniki (uczciwy protokół: TRAIN → OOS → HOLDOUT → szum, PO kosztach)

**STAGE A — wybór TF na TRAIN (2025-02/05/07/09), mediana ROI:**
m1 −67.8% (katastrofa: spread+chop) · m5 −1.9% · **m15 +2.7% (wybrany)** ·
h1 +0.2% · h2 +0.9% · h4 +0.2%.

**STAGE B — OOS wybranego m15 (5 nieoglądanych miesięcy):** **suma −17%**
(−5.3/−4.6/−9.1/+2.0/−0.0). **Prereg m15 ZAWIODŁ.** Ale w obu miesiącach
spadkowych (2026-03/06) long+short > tylko-long, a shorty dodatnie
(+321/+545) — właściwość „zarabia na spadkach" potwierdzona.

**Post-hoc na OOS:** wyższe TF + multi-day (flat_overnight=False) generalizują
lepiej: h1_hold suma **+9.3%**. ALE ~cały zysk z shortów w 2 krachach =
podejrzenie loterii. Wybór h1 patrząc na OOS = skażenie multiple-testing,
więc test na świętym holdoucie.

**HOLDOUT — h1_hold na 10 NIGDY nietkniętych miesiącach** (prereg reguła
decyzji zapisana przed biegiem):
- suma **+2.6%**, mediana **+0.1%**, min miesiąc −5.4%, dodatnich **5/10**,
  brak zaorania konta;
- GBM: 2026-02 real +1.9% > szum −3.4% (nad wszystkimi seedami) ✓,
  2026-04 +0.2% > −1.1% ~✓, 2025-06 −5.4% < −4.2% ✗ → **bije szum 2/3**.

## Werdykt

**Przewaga NIE potwierdzona — ale najmniej zły wynik projektu.** Na uczciwym
holdoucie to ~break-even (mediana miesiąca ≈ 0), z opanowanym ryzykiem i lekką
przewagą nad szumem (2/3). Przy ≥15 przetestowanych konfiguracjach DSR nie
certyfikowałby tego jako edge.

> **SPROSTOWANIE 2026-07-21.** Wcześniejsza wersja tego pliku twierdziła, że
> wyniki setów Best (+2775%) są „in-sample". To był BŁĄD: optymalizacja szła na
> oknie I–VII 2026, więc backtesty na 2025/2021 są OUT-OF-SAMPLE. Seria
> Test1–Test6 (na `tickDataFromServer`) została zweryfikowana replayem na
> naszych tikach — **odchyłka cen 0.000**, wyniki realne. Najlepszy zestaw P_D:
> +2631% OOS na całym 2025 przy DD −9%. Szczegóły i ryzyka: `docs/DECISIONS.md`.
> Wniosek dla tego modułu: różnica NIE leży (głównie) w wejściu, lecz w
> **geometrii ryzyka** — P_D ma stop $292 (4,4× szerszy niż nasze 2×ATR),
> trailing $34,29 uruchamiany dopiero po progu BE, i ryzyko 17,7% (17× nasze).
> Silnik dostał tryb absolutny (`sl_abs`/`trail_abs`/`trail_only_after_be`),
> żeby dało się to testować wprost.

Dwie właściwości są jednak realne i trwałe:
1. **Dwukierunkowość** — short realnie zarabia w krachach (2026-03/06:
   +5.1%/+4.3% na h1_hold). To lepiej niż long-biased Smart_Trade, który w
   tych miesiącach dostałby baty.
2. **Kontrola ryzyka** — najgorszy miesiąc holdout −5.4%, zero zaorania.

**Rekomendacja:** jedyny w projekcie kandydat wart **forward-testu DEMO
≥4 tygodnie** (Pepperstone, ryzyko 0.5–1%, NIE 40–55% jak sety Best). Realne
pieniądze dopiero, jeśli cienka przewaga z holdoutu utrzyma się na żywo.
Uczciwy ~break-even to ta sama ściana co reszta projektu — tylko widziana od
strony, która nie zaorze konta.

## Uruchomienie

```powershell
$env:PYTHONUTF8 = "1"
$env:PYTHONPATH = "research"
python -m quantlab_research.breakout_lab.run_lab <kat_parquet_tikow> <kat_wyj>
& C:\Users\Vizua\quantlab\research\.venv\Scripts\python.exe -m pytest research/tests/test_breakout_lab.py
```
