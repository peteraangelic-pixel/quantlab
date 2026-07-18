# B3 — kanon BTC i ramiona ulepszeń (2026-07-18)

Port rodziny B (eksperymenty 10–14 z `arena/` + laboratorium
`Documents/sqlite super/b3-research-lab`) do `quantlab_research/b3.py`,
z prerejestrowanymi hipotezami (wpisy `b3_*` w `research/experiments.jsonl`,
zapisane PRZED uruchomieniem testów).

## 1. Replikacja (kotwice — co do centa)

| kotwica | wynik portu | oczekiwane |
|---|---|---|
| XAUUSD seed 42, legacy | +1616.15 / +1131.69 / 1991 tx | +1616.15 / +1131.69 / 1991 |
| BTCUSD mediana seedów 1/42/555 | +7173.40 / +4753.40 | +7173 / +4753 (eksp. 14) |

Diagnoza po drodze: `b3_lab.py` z laboratorium budował stan dla celu BTCUSD
z sygnałami w kolejności słownika plików (XAU, EUR, US500), a oryginalna
bateria używała (EUR, US500, XAU). Ponieważ mutacja Gaussa losuje macierz
szumu w porządku wierszy Q, zamiana etykiet stanów NIE jest niewidoczna —
stąd rozjazd pojedynczych seedów (lab: seed 555 = +12272; bateria: +7173).
Port odtwarza kolejność z `b3_full_battery.py` per cel (`SIGNAL_ORDER`).
Szybki sampler softmax jest bitowo równy `Generator.choice`
(test `test_sampler_bitowo_rowny_choice`).

## 2. Kanon BTC (prerejestrowany) — OBLANY 3/4

16 seedów × 4 okna; koszt 20 USD/RT; DSR n_trials=64; benchmarki
AL / always-short / flat / pasywne vol-AL (koszt każdego rebalansu).

| okno (OOS) | mediana netto | seedy >0 | AL | always-short | DSR | koszt 2× |
|---|---:|---:|---:|---:|---:|---:|
| base 2024-04→2026-07 | +5491 | 13/16 | −3818 | +3798 | 0.434 | +2333 |
| long 2023-07→2026-07 | +14982 | 16/16 | +32736 | −32756 | 0.389 | +2360 |
| final_q3 2024-04→2025-05 | −657 | 2/16 | +44210 | −44230 | 0.288 | −1897 |
| final_q4 2025-05→2026-07 | **0 (0 tx)** | 0/16 | −47909 | **+47889** | 0.000 | 0 |

Kryteria: (a) wszystkie okna dodatnie — NIE; (b) > always-short w ≥3/4 —
TAK (jedyne); (c) DSR > 0.5 — NIE; (d) odporność na koszt 2× w ≥3/4 — NIE.

Werdykt: **beta reżimu treningowego + statystyka ekstremów rodziny ~50
komórek, nie timing.** Najbardziej wymowne jest final_q4: gdy wraca bessa
(always-short +47.9k), B3 gra **zero transakcji** — mechanizm, który miał
„taimować" spadki, stoi z boku. W każdym oknie istnieje pasywna strategia
lepsza lub równa medianie B3.

## 3. Ramiona ulepszeń (strict walk-forward) — ŻADNE nie przechodzi bramki

Bramka (ex ante): pobić pasywny odpowiednik netto na OBU foldach + nie
gorszy maxDD. XAUUSD, 5 seedów (mediany):

| ramię | fold1 (24-09→25-08) | fold2 (25-08→26-07) | pasywny odpowiednik |
|---|---:|---:|---|
| hybrid_binary | +506 | +448 | vol-AL binarny: **+985 / +696** |
| hybrid_continuous | +287 | +285 | 1/vol AL: **+717 / +692** |
| b3 (kontrola) | +168 | −141 | AL: +781 / +757 |
| B3-C (λ z walidacji) | −36 (λ=1) | +388 (λ=0) | max(AL, flat) |

- **Hybryda przegrywa z własnym pasywnym cieniem na obu foldach** —
  decyzje Q pogarszają czysty vol-targeting. Cała historyczna „przewaga"
  hybrydy to pasywny sizing zmienności.
- B3-C zgodnie z predykcją tnie obrót (~400 vs ~700 tx), ale nie bije
  benchmarków; wybór λ na walidacji niestabilny między foldami.
- BTCUSD w trybie strict: agenci w większości flat (fold2: 0 tx wszędzie).

Predykcje ex ante potwierdzone 3/3.

## 4. Dogrywka: długi horyzont 2018–2026 (pomysł użytkownika „10 lat")

Najdłuższa oś osiągalna z kanonicznym stanem (BTC-sygnał ogranicza od
2018): 42 545 barów H1, XAUUSD z gold-ai-trader `xauusd_h1_bid.csv`
(2004–2026, SHA-256 w JSON), 8 seedów, te same 4 okna frakcyjne,
DSR n_trials=72. Prereg: `b3_longspan_hypothesis`.

- **XAUUSD: mediana netto UJEMNA we wszystkich oknach** (−1323 / −426 /
  −151 / −1164; DSR ≤ 0.143). „88% benchmarku" z eksp. 13 było
  artefaktem okna 2024+ — na 8.4 roku B3 po prostu traci.
- **BTCUSD: komórka z eksp. 14 znika całkowicie** — przy treningu na
  2018–2020 (chop+hossa) polityka short się nie formuje i B3 gra
  **0 transakcji** w 3/4 okien. Jedyne dodatnie okno (OOS od 2020-07:
  +9197, 8/8, DSR 0.502 granicznie) to 13% ruchu always-long (+69 850)
  w hossie — beta, nie timing; koszt 2× tnie do +3837.

Werdykt: dłuższy horyzont nie ujawnia przewagi — demaskuje betę reżimu
treningowego do końca. Pliki: `longspan_xauusd.json`, `longspan_btcusd.json`.

## 5. Reprodukcja

```powershell
$env:PYTHONPATH = "<repo>\research"; $env:PYTHONUTF8 = "1"
python -m quantlab_research.b3 anchors --require-arena-hashes
python -m quantlab_research.b3 canon --target BTCUSD --workers 8
python -m quantlab_research.b3 improve --targets XAUUSD --workers 8
# wolne testy kotwic: QL_B3_ANCHORS=1 pytest research/tests/test_b3.py
```

Surowe wyniki: `btc_canon.json`, `improve_xauusd.json`, `improve_btcusd.json`
w tym katalogu. Werdykt kanoniczny: sekcja „Werdykty empiryczne"
w `docs/DECISIONS.md`.
