# Laboratorium 2026: pobić Smart_Trade na jego własnym reżimie (2026-07-25)

Decyzja użytkownika: oceniamy **wyłącznie 2026**. Uzasadnienie było trafne —
skoro reguły wejścia nie udało się odgadnąć, ocenianie kandydatów po
2022–2025 jest ocenianiem w cudzym reżimie. Zapisane ryzyko tej decyzji:
reguła dobrana na 2026 nie mówi nic o 2027, a okno testowe to ~3 miesiące.
Dlatego mimo zawężenia trzymamy podział w czasie: **uczenie I–IV, ocena
V–VII, progi wybierane wyłącznie na I–IV**.

Zmiana podejścia: nie zgadujemy, gdzie wchodził bot (to się nie udało —
`smc_reverse`), tylko uczymy modelu **wprost tego, co przy jego geometrii
wyjść daje dodatnie R**. Konkurencja, nie imitacja.

Geometria = dosłownie P_D: SL 292,35 / TP 292,35 / BE 49,7 (long) i 39,9
(short) / trailing 34,29 / MaxOpen 2, koszt 0,02% ceny. Dzięki temu nasze R
i R bota są w tej samej jednostce. Benchmark liczony w kodzie z jego
`events.json`, nie wpisany ręcznie.

## Wynik na oknie testowym V–VII 2026 (siatka M5)

| | n trx | suma R | win rate | R/trx |
|---|---|---|---|---|
| **Sufit ex post** (doskonała wiedza o przyszłości, 2 sloty) | 119 | **+25,6** | 100% | +0,215 |
| **Bot P_D** (rzeczywisty backtest) | 124 | **+23,7** | 100% | +0,191 |
| nasz model (regresja R, próg z I–IV) | 15 | **−3,6** | 60% | −0,242 |
| kontrola losowa (10 ziaren) | ~15 | mediana **−2,6**, najlepsze −0,21 | | |
| zawsze long | 36 | −4,5 | 72% | −0,126 |

Ten sam model na oknie uczącym I–IV: **59 trx, +17,6R, wr 98,3%,
+0,298 R/trx**. Czyli pełna inwersja: świetnie w treningu, gorzej od losowego
w teście — i to **wewnątrz tego samego roku, w tym samym reżimie, 3 miesiące
dalej**.

Przegląd 12 wariantów (2 modele × 6 progów, każdy policzony i raportowany):
**wszystkie ujemne na teście**, przy 100% win rate na treningu. Im ostrzejszy
próg (lepszy trening), tym gorszy test — monotoniczna inwersja.

| wariant | próg | trening suma R | test suma R |
|---|---|---|---|
| regresja R | 0,50 | +27,0 | −1,2 |
| regresja R | 0,80 | +20,3 | −1,8 |
| regresja R | 0,90 | +13,1 | −3,7 |
| klasyfikacja znaku R | 0,50 | +21,6 | −0,3 |
| klasyfikacja znaku R | 0,90 | +9,7 | −5,6 |
| klasyfikacja znaku R | 0,95 | +6,3 | −5,0 |

## Najważniejsze: ile w ogóle było do wzięcia

**Bot wyciska 92,3% sufitu** (+23,7R z dostępnych +25,6R). Sufit to wynik
gracza, który dla każdego zamknięcia bara M5 zna z góry R obu stron, wybiera
lepszą i układa optymalny harmonogram na 2 slotach.

To zmienia pytanie „czy da się go pobić". Przy tej geometrii wyjść w tym
oknie **nie ma miejsca na pobicie** — górna granica leży 8% nad nim i wymaga
znajomości przyszłości. Każda przewaga musiałaby przyjść ze zmiany geometrii
albo z innego instrumentu, nie z lepszego wybierania momentów.

Zastrzeżenie do sufitu: liczony jest na siatce M5, a bot wchodzi intrabar i
zamyka pozycje szybciej (mediana trzymania 10,1 h vs nasze 23,1 h — pewnie
przez `DailyProfitTarget`), więc recyklinguje sloty sprawniej. Jego zbiór
możliwości jest ciągle nieco większy niż nasz; przy siatce M15 sufit wynosił
+20,5R, czyli **poniżej** wyniku bota.

## Wnioski

1. **Nie da się go pobić lepszym wybieraniem wejść** — sufit jest 8% nad nim.
2. **Uczenie na 2026 nie przenosi się nawet na 2026.** Trening I–IV: 98–100%
   trafień. Test V–VII: gorzej niż losowo. To ta sama sygnatura co „AI-trener"
   i „system nagród" — im mocniej optymalizujemy przeszłość, tym doskonalsze
   przeuczenie. Zawężenie do jednego roku jej nie usuwa.
3. **Wysokie win rate niczego nie dowodzi.** Sufit i bot mają 100%, kontrola
   losowa ~72–78%, nasz model w treningu 98%. Ta geometria produkuje wysokie
   wr dla dowolnego wejścia — dlatego różnicuje dopiero suma R.

Kod: `research/quantlab_research/y2026_lab.py`, testy
`research/tests/test_y2026_lab.py` (8 asercji; jedna złapała realny błąd —
sufit liczony bez sprawdzania pojemności w całym przedziale pozycji był
zawyżony o ~2,5×).
