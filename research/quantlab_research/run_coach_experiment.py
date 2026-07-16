"""Przebieg eksperymentu "trener + DSR" na realnej historii XAUUSD H1.

Trzy ramiona na identycznej populacji startowej i identycznych foldach:
  heuristic — trener-rozsądek (deterministyczne reguły wg hipotezy usera),
  random    — kontrola: zmiany tej samej skali, bez kierunku,
  none      — kontrola: populacja nietknięta.
(Opcjonalnie: --llm base_url model — trener-LLM przez endpoint
OpenAI-compatible; wymaga lokalnego serwera, np. LM Studio.)

Werdykt: czy heuristic bije OBA ramiona kontrolne na OOS i czy jego DSR
(z licznikiem prób populacja×rundy) wskazuje realną przewagę. Wynik ląduje
w research/experiments.jsonl.

Uruchom: python -m quantlab_research.run_coach_experiment [--llm URL MODEL]
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import polars as pl

from quantlab_research.backtest import SPECS
from quantlab_research.coach import (
    DAY_MS,
    HeuristicCoach,
    LLMCoach,
    NullCoach,
    RandomCoach,
    openai_compat_client,
    run_coaching_experiment,
)
from quantlab_research.history import load_gold_history, to_pseudo_ticks

EXPERIMENTS = Path(__file__).resolve().parent.parent / "experiments.jsonl"


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    t0 = time.time()

    hist = load_gold_history()
    bars = pl.concat([hist["train"], hist["oos"]], how="vertical").sort("ts_ms")
    ticks = to_pseudo_ticks(bars).to_dicts()
    print(f"historia: {len(ticks)} pseudo-ticków H1 (2004-2026)")

    coaches = {
        "heuristic": HeuristicCoach(),
        "random": RandomCoach(seed=1),
        "none": NullCoach(),
    }
    if len(argv) >= 3 and argv[0] == "--llm":
        coaches["llm"] = LLMCoach(openai_compat_client(argv[1], argv[2]))
        print(f"trener LLM aktywny: {argv[1]} model={argv[2]}")

    results = run_coaching_experiment(
        ticks,
        spec=SPECS["XAUUSD"],
        coaches=coaches,
        population=24,
        rounds=3,
        is_window_ms=2 * 365 * DAY_MS,
        oos_window_ms=180 * DAY_MS,
        step_ms=365 * DAY_MS,
        seed=7,
    )

    print(
        f"\n{'trener':>10} {'OOS Sharpe/d':>13} {'OOS PnL suma':>13} "
        f"{'DSR':>7} {'IS Sharpe (fin)':>16}"
    )
    for name, r in results.items():
        print(
            f"{name:>10} {r.oos_sharpe:>13.4f} {r.oos_pnl_total:>13.0f} "
            f"{r.dsr:>7.4f} {r.mean_is_sharpe_final:>16.4f}"
        )

    h, rnd, non = results["heuristic"], results["random"], results["none"]
    beats_both = (
        h.oos_sharpe > rnd.oos_sharpe and h.oos_sharpe > non.oos_sharpe
    )
    print(
        f"\nheuristic bije obie kontrole OOS: {beats_both}; "
        f"DSR heuristic = {h.dsr:.3f} "
        f"({'realna przewaga' if h.dsr > 0.95 else 'nieodróżnialne od szumu/strojenia'})"
    )

    entry = {
        "ts": int(t0),
        "kind": "coach_vs_controls_walkforward",
        "data": "XAUUSD H1 pseudo-ticks 2004-2026 (Dukascopy)",
        "setup": {
            "population": 24,
            "rounds": 3,
            "is_years": 2,
            "oos_days": 180,
            "step_days": 365,
            "n_trials_dsr": 24 * 4,
        },
        "note": (
            "Test hipotezy: trener obserwujący błędy agentów (IS) poprawia "
            "wyniki OOS. Kontrole: random-coach (ta sama skala zmian bez "
            "kierunku) i brak trenera. DSR odpokutowuje liczbę prób."
        ),
        "results": {
            name: {
                "oos_sharpe_daily": round(r.oos_sharpe, 4),
                "oos_pnl_total_usd": round(r.oos_pnl_total, 0),
                "dsr": round(r.dsr, 4) if r.dsr == r.dsr else None,
                "mean_is_sharpe_final": round(r.mean_is_sharpe_final, 4),
            }
            for name, r in results.items()
        },
        "verdict_heuristic_beats_both_controls": beats_both,
    }
    with EXPERIMENTS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print(f"\nZapisano do {EXPERIMENTS.name} ({time.time() - t0:.0f} s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
