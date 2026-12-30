"""Pętla uczenia się — walk-forward, deflated Sharpe, rejestr eksperymentów.

To jest egzekucja protokołu z docs/DECISIONS.md w kodzie:

1. **Walk-forward** — parametry wybieramy TYLKO na oknie treningowym,
   metryki liczymy na oknie testowym, którego model nie widział; okno
   przesuwa się do przodu (expanding). Wynik OOS = to, co „zarobiłby"
   system w przyszłości przy tych regułach doboru.
2. **Deflated Sharpe (Bailey & López de Prado)** — Sharpe skorygowany o
   liczbę PRÓB: jeśli przetestowałeś 50 konfiguracji, najlepszy Sharpe
   w próbce jest zawyżony przypadkiem. DSR mówi, jaka jest szansa, że
   prawdziwy SR > SR od zera po korekcie o wielokrotne testowanie,
   skośność i kurtozę. DSR < 0.95 → konfiguracja nie przechodzi.
3. **Rejestr eksperymentów** — każdy run (params, metryki, seed, fold)
   do JSONL; `retrain()` wybiera najlepszą konfigurację wg OOS DSR/Sharpe.
   To jest „uczenie się z transakcji": nie neuron, tylko uczciwa
   ewolucja reguł na realnych kosztach.

Deterministyczne: brak losowości, wynik zależy wyłącznie od danych.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Callable

import numpy as np

from .desk import Desk, DeskConfig, periods_per_year
from .risk import RiskLimits

EULER_MASCHERONI = 0.5772156649015329


# -- statystyka -------------------------------------------------------
def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Kwantyl normalny — Newton na CDF (erf), dokładność ~1e-12.

    (Uwaga dla potomnych: pamięciowa implementacja Acklama jest pułapką —
    tu celowo liczymy od CDF, który MAMY dokładny.)
    """
    if not 0.0 < p < 1.0:
        raise ValueError("p poza (0,1)")
    x = 0.0
    for _ in range(300):
        f = _norm_cdf(x) - p
        pdf = math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)
        dx = f / pdf
        x -= dx
        if abs(dx) < 1e-12:
            break
    return x


def deflated_sharpe(
    returns: "np.ndarray | list[float]",
    trial_sharpes: "np.ndarray | list[float]",
    periods_per_year: float = 365.0 * 1440.0,
) -> dict:
    """DSR wg Bailey & López de Prado (2014).

    `returns` — per-bar zwroty NAGRANE przez system (OOS!),
    `trial_sharpes` — Sharpe'y (annualizowane) WSZYSTKICH przetestowanych
    konfiguracji (rejestr); z nich szacujemy wariancję prób i prog „najlepszego
    z N przypadkiem".

    Zwraca: dsr (prawdopodobieństwo 0..1), sr_annualized, n_trials.
    DSR >= 0.95 to próg akceptacji strategii (DECISIONS.md).
    """
    r = np.asarray(list(returns), dtype=float)
    r = r[np.isfinite(r)]
    n = len(r)
    if n < 10:
        return {"dsr": None, "sr_annualized": None, "n_trials": len(trial_sharpes),
                "reason": f"za mało próbek OOS ({n} < 10)"}
    sd = r.std(ddof=1)
    if sd <= 0:
        return {"dsr": None, "sr_annualized": None, "n_trials": len(trial_sharpes),
                "reason": "zero wariacji zwrotów"}
    sr = float(r.mean() / sd)  # per-bar
    sr_ann = sr * math.sqrt(periods_per_year)
    trials = [t / math.sqrt(periods_per_year) for t in trial_sharpes
              if t is not None and math.isfinite(t)]
    n_trials = max(len(trials), 1)
    v = float(np.var(trials, ddof=1)) if len(trials) >= 2 else 0.0
    if n_trials < 2:
        sr0 = 0.0  # jedna próba = brak korekty na wielokrotne testowanie
    else:
        # Prog „najlepszy z N przypadkiem" (expected max SR)
        z1 = _norm_ppf(1.0 - 1.0 / n_trials)
        z2 = _norm_ppf(1.0 - 1.0 / (n_trials * math.e))
        sr0 = math.sqrt(max(v, 0.0)) * ((1 - EULER_MASCHERONI) * z1 + EULER_MASCHERONI * z2)
    g3 = float(((r - r.mean()) ** 3).mean() / sd**3)
    g4 = float(((r - r.mean()) ** 4).mean() / sd**4)  # kurtoza zwykła
    denom2 = 1.0 - g3 * sr + (g4 - 1.0) / 4.0 * sr * sr
    dsr = _norm_cdf((sr - sr0) * math.sqrt(n - 1) / math.sqrt(max(denom2, 1e-12)))
    return {"dsr": float(dsr), "sr_annualized": float(sr_ann),
            "n_trials": n_trials, "sr0_annualized": float(sr0 * math.sqrt(periods_per_year)),
            "reason": None}


# -- rejestr eksperymentów -------------------------------------------
class ExperimentStore:
    """JSONL: jeden wpis = jeden eksperyment (konfiguracja + metryki OOS)."""

    def __init__(self, path: "str | Path"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: dict) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def all(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").strip().splitlines():
            if line.strip():
                out.append(json.loads(line))
        return out


def _fold_returns(equity: list[float]) -> list[float]:
    eq = np.asarray(equity, dtype=float)
    if len(eq) < 2:
        return []
    return list(eq[1:] / eq[:-1] - 1.0)


def walk_forward(
    bars,
    strategy_factory: "Callable[[dict], Callable]",
    param_grid: "list[dict]",
    timeframe: str = "1m",
    k_folds: int = 4,
    starting_cash: float = 10_000.0,
    fee_rate: float = 0.001,
    registry: "ExperimentStore | None" = None,
    tags: "dict | None" = None,
) -> dict:
    """Expanding-window walk-forward + wybór parametrów na treningu.

    Zwraca: OOS zwroty, metryki OOS, DSR po korekcie o |param_grid|,
    rekordy per-fold. Deterministyczne.
    """
    n = len(bars)
    if n < (k_folds + 1) * 30:
        raise ValueError(f"za mało świec ({n}) na {k_folds} foldów — daj więcej danych")
    step = n // (k_folds + 1)
    oos_returns: list[float] = []
    records: list[dict] = []
    # Sharpe per KONFIGURACJI (średnia po foldach) — N prób = |grid|,
    # a wariancja próby szacowana na tych średnich (Bailey & López de Prado).
    config_sharpes: "dict[str, list[float]]" = {}
    config_order: "list[str]" = []

    for f in range(1, k_folds + 1):
        train = bars[: f * step]
        test = bars[f * step : (f + 1) * step]
        fold_best: "tuple[float, dict, dict] | None" = None
        for params in param_grid:
            d = Desk(DeskConfig(
                strategy=strategy_factory(params),  # type: ignore[arg-type]
                timeframe=timeframe,
                starting_cash=starting_cash,
                fee_rate=fee_rate,
            ))
            m = d.run(train)
            key = json.dumps(params, sort_keys=True)
            if key not in config_sharpes:
                config_sharpes[key] = []
                config_order.append(key)
            config_sharpes[key].append(float(m["sharpe"]))
            if fold_best is None or m["sharpe"] > fold_best[0]:
                fold_best = (float(m["sharpe"]), params, m)
        assert fold_best is not None
        _, best_params, _is_m = fold_best

        dt = Desk(DeskConfig(
            strategy=strategy_factory(best_params),  # type: ignore[arg-type]
            timeframe=timeframe,
            starting_cash=starting_cash,
            fee_rate=fee_rate,
        ))
        dt.run(test)
        oos_m = dt.summary()
        rets = _fold_returns([e["equity"] for e in dt.equity_curve])
        oos_returns.extend(rets)
        rec = {
            "fold": f,
            "train_bars": len(train),
            "test_bars": len(test),
            "best_params": best_params,
            "is_sharpe": fold_best[0],
            "oos_pnl": oos_m["total_pnl"],
            "oos_sharpe": oos_m["sharpe"],
            "oos_max_dd": oos_m["max_drawdown"],
            "oos_fills": oos_m["n_fills"],
            "kill_switch": oos_m["kill_switch"],
            **(tags or {}),
        }
        records.append(rec)
        if registry is not None:
            registry.append(rec)

    ppy = periods_per_year(timeframe)
    trial_means = [float(np.mean(v)) for v in config_sharpes.values()]
    dsr = deflated_sharpe(oos_returns, trial_means, ppy)
    summary = {
        "k_folds": k_folds,
        "n_trials": len(param_grid),
        "oos_returns_n": len(oos_returns),
        "oos_total_pnl": float(sum(r * starting_cash for r in oos_returns)),
        "dsr": dsr,
        "accepted": bool(dsr["dsr"] is not None and dsr["dsr"] >= 0.95),
        "records": records,
    }
    if registry is not None:
        registry.append({
            "kind": "walk_forward_summary",
            "accepted": summary["accepted"],
            "dsr": dsr["dsr"],
            "sr_annualized": dsr["sr_annualized"],
            "n_trials": summary["n_trials"],
            **(tags or {}),
        })
    return summary


def retrain(registry: "str | Path", out: "str | Path") -> dict:
    """„Nocna zmiana": wybierz najlepszą konfigurację z rejestru (OOS).

    Kryterium: najwyższy średni oos_sharpe wśród konfiguracji z >=1 foldem,
    z przepustką kill_switch=False. Wynik → best_config.json (jest to
    KONFIGURACJA reguł, nie obietnica zysku).
    """
    recs = ExperimentStore(registry).all()
    fold_recs = [r for r in recs if r.get("kind") is None and "best_params" in r]
    if not fold_recs:
        raise RuntimeError("rejestr pusty — najpierw walk_forward")
    by_cfg: "dict[str, list[dict]]" = {}
    for r in fold_recs:
        key = json.dumps(r["best_params"], sort_keys=True)
        by_cfg.setdefault(key, []).append(r)
    scored = []
    for key, rs in by_cfg.items():
        if any(r.get("kill_switch") for r in rs):
            continue  # konfiguracje, które doprowadziły do kill switcha — odpadają
        scored.append((
            float(np.mean([r["oos_sharpe"] for r in rs])),
            float(np.mean([r["oos_pnl"] for r in rs])),
            key,
            len(rs),
        ))
    if not scored:
        raise RuntimeError("wszystkie konfiguracje wpadły w kill switch — brak kandydata")
    scored.sort(reverse=True)
    best_sharpe, best_pnl, best_key, folds = scored[0]
    best = {
        "params": json.loads(best_key),
        "mean_oos_sharpe": best_sharpe,
        "mean_oos_pnl": best_pnl,
        "folds": folds,
        "candidates": len(scored),
    }
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(best, indent=2), encoding="utf-8")
    return best
