# Eksperyment 6: „AI-trener" nadzorujący i poprawiający boty — wyniki

Data: 2026-07-16. Kod: `coach_test.py` (seed=42). Dane: XAUUSD H1 2022–2026,
koszty 0.47 $/oz RT. TRAIN 2022–23 (trener widzi tylko to) / OOS 2024–26.
Kontrola: błądzenie losowe.

## Testowany pomysł (dosłownie z opisu użytkownika)

Lokalny model AI ogląda populację botów, diagnozuje błędy („za szybko
wyszedł", „za długo trzymał", „wchodzi za często"), wprowadza poprawki,
daje kolejne szanse — iteracyjnie. Boty dostały też większą „elastyczność":
5-parametrowy genom z trailing-exitem (parametr cierpliwości/odwagi E).

## Dwa warianty trenera

1. **Trener w stylu użytkownika:** po każdej rundzie diagnozuje najczęstszy
   błąd populacji z realnej telemetrii (ile zysku zostało na stole po
   wyjściu vs ile oddano trzymając) i koryguje właściwy parametr wszystkim;
   klonuje najlepszych w miejsce najgorszych. 15 rund, 200 botów.
2. **Trener IDEALNY:** hill-climbing — każda poprawka jest faktycznie
   najlepsza możliwa na obserwowanych danych. To jest GÓRNA GRANICA
   każdego LLM-trenera: żaden model AI nie poprawi bota lepiej, niż
   przeszukanie, które zawsze wybiera najlepszą poprawkę.

## Wyniki

| trener | TRAIN (widziany) | OOS (nigdy nie widziany) |
|---|---|---|
| styl użytkownika | **+$271** (rósł z rundy na rundę!) | **−$553** |
| idealny | **+$551** | **−$2 200** |
| idealny na CZYSTYM SZUMIE | **+$632** | — |

Kluczowe obserwacje:

1. **Pętla poprawek DZIAŁA na treningu dokładnie tak, jak wyobraża sobie
   użytkownik**: mediana populacji rosła z −$248 do +$112, diagnozy błędów
   były sensowne („za długo trzymają → ciaśniejszy trailing"), champion
   poprawiał się z rundy na rundę. Wygląda to jak uczenie się. **Jest to
   dopasowywanie się.**
2. **Im lepszy trener, tym GORZEJ na OOS**: idealny trener (+$551 TRAIN)
   stracił OOS 4× więcej (−$2 200) niż trener prostszy (−$553). Lepsza
   optymalizacja przeszłości = doskonalsze przeuczenie = większa strata
   na przyszłości. To samo prawo co w eksperymencie 2 (drabina ML).
3. **Na czystym szumie trener „poprawił" boty najlepiej ze wszystkich**
   (+$632) — mimo że tam z definicji nie ma się czego nauczyć. Pętla
   „obserwuj → poprawiaj → powtórz" generuje rosnące wyniki NIEZALEŻNIE
   od tego, czy w danych jest sygnał. Rosnąca krzywa poprawek nie jest
   dowodem uczenia się rynku.

## Dlaczego LLM nie zmienia tego wniosku

Diagnozy trenera („za szybko wyszedł") są POPRAWNE — ale tylko wobec
przeszłości, którą widzi. „Za szybko" na danych 2022–23 nie znaczy
„za szybko" w 2024. LLM (lokalny Qwen, Hermes, dowolny) robiłby dokładnie
tę samą pętlę, tylko: wolniej (sekundy vs mikrosekundy na ocenę),
niedeterministycznie i z halucynacjami. Idealny trener z tego eksperymentu
jest matematyczną górną granicą każdego takiego systemu — i przegrywa OOS
z kretesem. Problem nie leży w sztywności botów ani w braku inteligencji
nadzorcy. Leży w tym, że na tym horyzoncie w danych nie ma sygnału,
którego można by się nauczyć — a im sprawniej system „się uczy", tym
szybciej zapamiętuje szum.

Szósty eksperyment serii, szósty raz ta sama sygnatura.
