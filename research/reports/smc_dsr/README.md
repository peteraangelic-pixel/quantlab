# DSR reguły SMC premium/discount z licznikiem prób (2026-07-25)

Ostatni otwarty punkt z przekazania („DSR z licznikiem prób dla własnej
reguły ~15–20 wariantów — jeśli przeżyje"). Kod: `smc_dsr.py`, parytet
symulacji wyjścia z `smc_tick_control.sim_R` pilnowany testami
(`research/tests/test_smc_dsr.py`, 22 asercje).

## Dlaczego to było konieczne

`smc_tick_control` pokazał, że reguła bije 10 losowych seedów na 3
instrumentach. To **nie wystarcza**: progi 0,70/0,30/1,0 nie spadły z nieba —
zostały wybrane przeglądem rodziny na danych 2025/2026. Własny werdykt
projektu („Ranking areny / best-of-N", DECISIONS.md) mówi, że najlepszy wynik
z rodziny N wariantów jest zawyżony przez samą statystykę ekstremów.

Rodzina: PREM ∈ {0,65; 0,70; 0,75} × DISC ∈ {0,25; 0,30; 0,35} × ATRM ∈
{0,8; 1,0; 1,2} = **27 wariantów**, każdy liczony na tikach, Sharpe per
transakcja z serii R. Kryterium ex ante: **DSR ≥ 0,95** = przewaga
certyfikowana; < 0,5 = nieodróżnialne od ekstremum rodziny.

## Wynik

| okno | warianty dodatnie | kanoniczny (0,70/0,30/1,0) | najlepszy | DSR najl. | werdykt |
|---|---|---|---|---|---|
| 2024-01…2026-07 (**okno doboru progów**) | **27/27** | +33,5R, wr 89,4%, SR +0,142 | +29,3R, SR +0,216 | **0,983** | certyfikowana |
| 2022-01…2023-12 (**holdout, progów tu nie dobierano**) | **1/27** | −5,8R, wr 83,3%, SR −0,030 | +1,1R, SR +0,005 | **0,140** | nieodróżnialne |

Kolejność była taka: najpierw policzone okno 2024–2026 (DSR 0,983 —
wyglądało na certyfikację), potem, **przed zobaczeniem wyniku**, ta sama
rodzina na osi 2022–2023, której nie użyto do wyboru progów. Oś holdoutowa
kasuje wynik: mediana rodziny −7,6R, 26 z 27 wariantów na minusie, DSR
kanonicznego 0,039.

## Co to znaczy

**DSR liczony na oknie doboru progów nie chroni przed niczym.** Korekta na
27 prób jest mała (wariancja Sharpe'ów rodziny 0,0015 → próg SR* zaledwie
0,079), bo rodzina jest jednorodna — wszystkie warianty dzielą ten sam
mechanizm i ten sam reżim. Statystyka ekstremów łapie różnorodność wariantów,
a **nie łapie tego, że całe okno zostało wcześniej obejrzane**. Świeża oś
czasu wykrywa to natychmiast.

To jest ta sama sygnatura, co reszta werdyktów projektu: „27/27 wariantów
dodatnich" na obejrzanym oknie brzmi jak solidność mechanizmu, a jest
wspólną betą reżimu (złoto 2024–2026 to hossa z regularnymi korektami, w
której kupowanie dyskonta działa z definicji).

**Wniosek: reguła SMC premium/discount NIE ma certyfikowanej przewagi.**
Wynik z `smc_tick_control` (nadwyżka nad 10 losowymi seedami) trzeba czytać
jako własność okna 2024–2026, nie jako własność reguły. Poprzedni zapis
„reguła przeżyła uczciwy test wg reguły decyzji" **wymaga korekty**: reguła
przeżyła test na oknie, na którym ją strojono.

## Konsekwencja dla `QuantlabSmcPremiumDiscount.cs`

cBot zostaje jako **narzędzie badawcze** (parytet implementacji z silnikiem),
nie kandydat do pieniędzy. Forward-demo tej reguły nie ma sensu przed
znalezieniem konfiguracji, która przechodzi holdout — a żadna z 27 nie
przechodzi.
