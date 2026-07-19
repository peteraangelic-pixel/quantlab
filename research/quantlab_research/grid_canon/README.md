# Kanon tickowy grid („żniwa zakresu") — procedura

Spec prerejestrowany: `cboty/SPEC_GRID_KANON_CLAUDE_CODE.md` (Arena.ai, 2026-07-19,
zaakceptowany przez użytkownika). Hipoteza i predykcje ex ante:
`research/experiments.jsonl`, wpis `hipoteza-kanon-grid-ticki`.

## Uruchomienie (z korzenia repo, venv research)

```powershell
$env:PYTHONUTF8 = "1"
python -m quantlab_research.grid_canon.run_canon C:\Users\Vizua\quantlab\data\ticks <katalog_wyj>
```

Wyjście: `raport_kanon.md`, `kanon_wyniki.json` (z hashami plików wejściowych),
`equity_<wariant>.csv` (dzienne PnL — do niezależnej repliki w Arena-lab).

## Zasady twarde

- Warianty W1/W2/W3 **zamrożone** w `engine.py` (test `test_w1_w3_frozen_params`
  pilnuje wartości). Zmiana parametru = nowa próba w liczniku DSR.
- Fill: buy-limit ⇔ ask ≤ limit (po cenie limitu), TP long po bid; market
  po przeciwnej stronie księgi; margin-gate 1:30 / MinFreeMargin 50%.
- Koszty: komisja $0.035/oz/side; spread w danych; swap tylko przy naruszeniu
  ASSERT flat-na-noc (WARN).
- Przy N dni < 30: status raportu CZĘŚCIOWY — nie wyciągać werdyktu końcowego.
- Werdykt ✅/⛔ do DECISIONS.md dopiero po ≥6 tygodniach ticków i rozliczeniu
  predykcji PA–PE (Arena) i CA–CC (Claude) z experiments.jsonl.

## Stan na 2026-07-19 (bieg 1, CZĘŚCIOWY — ~3 sesje 15–17.07)

Wszystkie warianty net>0, ale: W1 oblewa kontrolę GBM (mediana szumu +643
vs 0.5×net=416 — zysk tygodnia w większości odtwarzalny na szumie); W2/W3
przechodzą GBM, lecz nie biją AL-intraday (+707; tydzień wzrostowy na złocie).
Dziura w danych: 16.07 15:31 UTC luka 15.3 h (incydent feedu). Wnioski dopiero
po dozbieraniu danych.

## WERDYKT KOŃCOWY (bieg 2, 2026-07-19): ⛔ OBALONE

Bieg na 69M tików historycznych z eksportu cTrader (bid+ask, zwalidowany vs
recorder: |Δbid| mediana 0.000; eksport wykonany cBotem TickExporter na
„Tick data from server"). Okna prerejestrowane w experiments.jsonl PRZED
biegiem. Wyniki per okno: `wyniki/*.json`. Sedno:

- 2025 pełny: W1 −11 006, W2 −7 381, W3 −7 512 (AL-intraday +43 300);
  margin-gate blokował 30–40% filli.
- 2026 (do 17.07): W1 +6 744 ≈ mediana GBM +5 604 (nieodróżnialne od szumu);
  W2/W3 ujemne; AS-intraday +47 967.
- Kontrola GBM 2025: W1 na czystym szumie +24 419 — grid zarabia na szumie
  WIĘCEJ niż na realnym (trendującym) złocie.

Wszystkie 3 warianty oblewają kryteria 1–5 specu na obu pełnych oknach.
Werdykt ⛔ w `docs/DECISIONS.md`; rozliczenie predykcji PA–PE/CA–CC w
experiments.jsonl (wpis `wynik-kanon-grid-ticki`). Wątek grid zamknięty
do czasu nowego źródła sygnału.
