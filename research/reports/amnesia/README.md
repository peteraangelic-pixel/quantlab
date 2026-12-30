# Amnezyjny B3 — agent bez treningu, pamięć 60–120 min (2026-07-19)

Pomysł usera: skoro trening na przeszłości (B3, hybryda, długi horyzont,
sam 2026) za każdym razem okazywał się betą reżimu, to **nie trenujmy
wcale** — niech agent widzi wyłącznie ostatnie 1–2 h na M1 i gra na
zjawiskach tłumu: impuls → wyhamowanie → wahanie (niezdecydowanie) →
rozstrzygnięcie, z „fałszywym odbiciem" po pierwszym zjeździe.

Prerejestracja: `experiments.jsonl` (hipoteza + aneks multi-symbol,
parametry a priori PRZED pierwszym uruchomieniem). Kod:
`quantlab_research/amnesia.py`, testy `tests/test_amnesia.py`.

## Dane

- M1 z Open API (`backfill`, ProtoOAGetTrendbarsReq), 2024-01-02 →
  2026-07-17, ~5,87 mln barów: XAUUSD, EURUSD, USDJPY, US500, NAS100,
  BTCUSD. **XTIUSD: demo nie zwraca M1 w ogóle** (spójne z brakiem
  streamu tików) — poza badaniem.
- Walidacja mikro: M1 z własnych tików recordera 14–18.07 (realny
  spread), `tick_validation.json`.
- Koszty RT: kanon b3.py (XAUUSD 0.47, BTCUSD 20, EURUSD 0.00012,
  US500 0.60) + NAS100 1.10 (mediana nagrań), USDJPY 0.012 (demo ściska
  spread do 0,1 pipa — artefakt; przyjęto 1,2 pipa).

## Wynik: OBLANE (0 kandydatów wg prerejestrowanych kryteriów)

Kryteria: netto>0 w obu połowach ∧ > max(AL/AS/flat) w obu ∧ przeżywa
koszt 2×; DSR dla kandydatów (pominięte — brak kandydatów).

| ramię | wynik |
|---|---|
| `onlineq` (Q-learning z zapominaniem, półżycie 90 min) | katastrofa wszędzie: od −25 (EURUSD) do −1,83 mln USD (BTCUSD) mediany netto; 300–620 tys. transakcji na połowę próby — bez pretreningu softmax nie zdąża się nauczyć niczego w 1,5 h pamięci, miele obrót i płaci spread |
| `phase` (wybicie z wahania) | ujemne wszędzie poza NAS100-h1 (+437), które w h2 oddaje −973; ~3 tys. zmian pozycji na połowę |
| `fakeout` (wejście po fałszywym odbiciu) | **jedyne żywe ramię**: NAS100 **+755/+425 w obu połowach, odporne na koszt 2× (+447/+148)**, obrót niski (~1 tys. wejść / 2,5 roku); ale always-long dał 1865/7224 — kryterium „bij pasywa" oblane. XAUUSD −28/+143 (niestabilne), reszta ujemna |

Wrażliwość okna: W=120 łagodzi straty (mniej wejść), W=60 pogarsza —
żadnego ramienia nie ratuje.

## Interpretacja

1. **Amnezja nie tworzy sygnału.** Zdjęcie treningu usuwa betę reżimu,
   ale nie zostawia przewagi: okno 1–2 h na M1 nie zawiera informacji
   pokrywającej spread CFD. To komplementarne do werdyktu ticklag
   (sygnał sekundowy istnieje, spread go zjada) — na minutach nawet
   statystycznego sygnału nie widać.
2. **Mechanizm „fałszywego odbicia" usera jest najlepszym z trzech
   ramion** — dodatni i kosztoodporny na NAS100, przegrywa tylko z betą
   hossy. Selektywność (rzadkie wejścia) to jedyna cecha, która
   przetrwała zderzenie z kosztami.
3. **Online-RL bez pretreningu odpada definitywnie** — softmax na
   świeżej tabeli Q to generator obrotu, nie decyzji.

## Etapy dalsze (plan usera)

- **Etap 2**: fakeout × metronom zmienności (jedyna potwierdzona
  regularność projektu): wejścia tylko w oknach eventowych instrumentu;
  ewentualnie inne metody quantlabu jako filtry (nie prognozy).
- **Etap 3**: hybrydy + mały LLM (LM Studio) jako klasyfikator
  kontekstu/reżimu — nie decydent handlowy.
