# Forward-test Smart_Trade: protokół i narzędzia (2026-07-25)

## Dlaczego nie ma tu „naszego lepszego bota"

Prośba brzmiała: cBot chodzący na żywo, co najmniej tak dobry jak sprawdzony
Smart_Trade. **Nie umiem takiego zbudować i nie będę udawał, że umiem.** Stan
pomiarów:

| próba | wynik |
|---|---|
| odtworzenie reguły wejścia z 2502 jego transakcji | sufit AUC 0,67 (próg ex ante 0,75) |
| uczenie wprost pod jego geometrię, 2026 | trening +17,6R / wr 98,3% → test −3,6R / wr 60% |
| 12 wariantów modelu (2 modele × 6 progów) | wszystkie ujemne na teście |
| 8 przejrzystych reguł (metronom, wybicie, ekstremum, SMC, ± filtr zmienności) | **żadna nie bije losowej**; najlepsza po treningu (+2,9R) daje −3,6R na teście przy medianie losowych −1,4R |
| własna reguła SMC, DSR z licznikiem prób | 0,14 na holdoucie (26 z 27 wariantów ujemnych) |
| ile zostaje do wzięcia | bot wyciska **92,3% sufitu** swojej geometrii |

Bot z mojej ręki byłby rzutem monetą minus koszty. To, czego brakuje, to nie
lepszy model — to **przewaga w wejściu, której nie mam**.

## Co jest zamiast tego

Dwie rzeczy, które realnie zmniejszają ryzyko przy uruchamianiu **sprawdzonego**
bota na żywo, plus jedna korekta.

### 1. `QuantlabRiskSupervisor.cs` — nadzorca konta

Nie otwiera pozycji. Chodzi obok dowolnego bota i egzekwuje granice, które
zmierzyliśmy na jego własnych backtestach:

- **ekspozycja kierunkowa ≤ 140% equity** — granica, która w backtestach
  rozdzieliła zwycięzców (≤135,6%) od przegranych (166,3% i 397,9%). Dwie
  konfiguracje z identycznymi parametrami wejścia dały +398,5% i −71,7%,
  różniąc się wyłącznie ryzykiem 25% vs 40,6%;
- **trafialność krocząca vs próg opłacalności 83,7%** — poniżej tego progu
  geometria przestaje się opłacać niezależnie od wyglądu salda. Alarm pojawia
  się, zanim zobaczysz to na equity;
- twardy stop dzienny i obsunięcia od szczytu, kill-switch przez plik (ten sam
  kontrakt co `crates/trader` i `crates/runner`);
- log CSV każdej zamkniętej pozycji — materiał do punktu 2.

Domyślnie tylko **alarmuje**; egzekwowanie (`EnforceExposure`,
`StopOnLowWinRate`) włączasz świadomie.

### 2. `forward_monitor.py` — werdykt po kryteriach, nie po krzywej

Zamienia log nadzorcy w ocenę wg reguł ustalonych **przed** startem. Kryteria:
minimalna liczba transakcji, trafialność krocząca ≥ 83,7%, ekspozycja ≤ 140%,
oraz **R/trx nie poniżej 10. percentyla rozkładu backtestowego**.

To ostatnie kryterium jest najważniejsze i najmniej oczywiste: bot może
zarabiać i *jednocześnie* przestać przypominać swój backtest (np. przez inne
fille na żywo). Wtedy backtest przestaje być jego modelem — i przestaje być
podstawą do zwiększania stawek. Test `test_zysk_nie_maskuje_odstepstwa`
pilnuje dokładnie tego przypadku.

### 3. Korekta: `QuantlabSmcPremiumDiscount.cs` reklamował wycofane wyniki

Nagłówek pliku obiecywał „+25,7R US500 / +57,3R XAUUSD, bije 10/10 seedów"
i „mapę odporności 2022–2026". To są liczby **sprzed naprawy look-aheadu**,
wycofane. Aktualny stan (DSR 0,14 na holdoucie) jest teraz w nagłówku.
Plik zostaje jako narzędzie badawcze i ramię kontrolne, nie kandydat do
pieniędzy.

## Protokół (4 tygodnie, kryteria z góry)

1. Smart_Trade na P_D na demo, ryzyko **1–2%** (nie 17,7% — to było
   utrzymywalne tylko przy ~100% trafień; przy 3/5/10/17,7% zmierzone max DD
   wynosi −19/−30/−53/−76%).
2. `QuantlabRiskSupervisor` na tym samym koncie, `CsvPath` ustawione,
   egzekwowanie wyłączone (tryb obserwacyjny) — chcemy zobaczyć prawdę, nie
   przyciętą prawdę.
3. Po ≥30 zamkniętych transakcjach:
   `python -m quantlab_research.forward_monitor <log.csv> --events <events.json>`
4. Werdykt:
   - **ZGODNY Z BACKTESTEM** → dopiero teraz rozmowa o pieniądzach i o tym,
     czy licencja jest warta swojej ceny;
   - **ODSTĘPSTWO** → backtest nie jest modelem tego bota na żywo; koniec
     tematu, niezależnie od tego, jak wygląda saldo.

Uczciwe zastrzeżenie do samego protokołu: cztery tygodnie i ~30 transakcji to
mała próba. Wykryje rozjazd gruby (fille, reżim, ekspozycja), nie wykryje
subtelnej erozji przewagi. Nie ma sposobu, żeby obejść to szybciej — poza
czekaniem dłużej.
