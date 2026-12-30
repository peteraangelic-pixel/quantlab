"""Harness re-selekcji walk-forward (Etap 5 / werdykt Etapu 2).

Pytanie werdyktu: czy selekcja agentów (np. top-K trend_followerów po Sharpe
in-sample) NIESIE INFORMACJĘ, czy to loteria? Dotychczas: corr rang IS↔OOS
≈ 0 na areny; ten harness formalizuje test i dokłada kontrole + DSR.

Wejście: macierz zwrotów per okres × strategia (T, N) — zbudowana z backtestu
populacji (każda kolumna = jedna strategia, każdy wiersz = zwrot w okresie).
Metoda: przesuwane okno IS→OOS z embargiem; w każdym foldzie wybierz top-K po
Sharpe IS, zmierz ich OOS; porównaj z kontrolą (losowy wybór K oraz średnia
wszystkich). Werdykt = czy selekcja bije kontrolę i czy rang IS przewiduje
rang OOS (Spearman).

Zwroty są PER OKRES (dowolna częstotliwość — bar/dzień); harness jest
bezjednostkowy. DSR liczony na spuli OOS zwycięzcy względem N prób.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from quantlab_research.deflated_sharpe import (
    deflated_sharpe_ratio,
    sharpe_ratio,
)


@dataclass
class Fold:
    is_slice: slice
    oos_slice: slice


def walk_forward_folds(
    n_periods: int,
    is_window: int,
    oos_window: int,
    step: int | None = None,
    embargo: int = 0,
) -> list[Fold]:
    """Przesuwane foldy IS→OOS. embargo = liczba okresów wyrzuconych między
    końcem IS a początkiem OOS (przeciw wyciekowi przez autokorelację).
    step domyślnie = oos_window (foldy nienachodzące na OOS)."""
    step = step if step is not None else oos_window
    folds: list[Fold] = []
    start = 0
    while True:
        is_end = start + is_window
        oos_start = is_end + embargo
        oos_end = oos_start + oos_window
        if oos_end > n_periods:
            break
        folds.append(Fold(slice(start, is_end), slice(oos_start, oos_end)))
        start += step
    return folds


def _rank_corr(a: np.ndarray, b: np.ndarray) -> float:
    """Korelacja rang Spearmana (bez scipy — ranki + Pearson)."""
    if len(a) < 3:
        return float("nan")
    ra = np.argsort(np.argsort(a))
    rb = np.argsort(np.argsort(b))
    ra = ra - ra.mean()
    rb = rb - rb.mean()
    denom = math.sqrt(float((ra**2).sum()) * float((rb**2).sum()))
    if denom == 0:
        return float("nan")
    return float((ra * rb).sum() / denom)


@dataclass
class ReselectionResult:
    n_folds: int
    n_strategies: int
    is_oos_rank_corr: float  # średni Spearman IS↔OOS Sharpe po foldach
    oos_sharpe_selected: float  # Sharpe spuli OOS top-K
    oos_sharpe_random: float  # kontrola: losowy wybór K
    oos_sharpe_all: float  # kontrola: wszystkie strategie
    deflated_sharpe: float  # DSR spuli OOS zwycięzcy vs N prób
    selected_beats_random: bool


def run_reselection(
    returns: np.ndarray,
    is_window: int,
    oos_window: int,
    n_select: int = 20,
    step: int | None = None,
    embargo: int = 0,
    seed: int = 0,
) -> ReselectionResult:
    """Pełny test re-selekcji walk-forward na macierzy zwrotów (T, N).

    Dla każdego foldu: ranking po Sharpe IS -> top-K; zbiera ich zwroty OOS
    (spula) oraz zwroty losowego K i wszystkich (kontrole). Na końcu: Sharpe
    każdej spuli, średni Spearman IS↔OOS, DSR spuli selekcji względem N prób."""
    r = np.asarray(returns, dtype=float)
    if r.ndim != 2:
        raise ValueError("returns musi być 2D (okresy × strategie)")
    t, n = r.shape
    n_select = min(n_select, n)
    rng = np.random.default_rng(seed)
    folds = walk_forward_folds(t, is_window, oos_window, step, embargo)
    if not folds:
        raise ValueError("za krótka próbka na choćby jeden fold IS+OOS")

    oos_selected: list[float] = []
    oos_random: list[float] = []
    oos_all: list[float] = []
    rank_corrs: list[float] = []

    for fold in folds:
        is_r = r[fold.is_slice]
        oos_r = r[fold.oos_slice]
        is_sharpe = np.array([sharpe_ratio(is_r[:, j]) for j in range(n)])
        oos_sharpe = np.array([sharpe_ratio(oos_r[:, j]) for j in range(n)])
        rank_corrs.append(_rank_corr(is_sharpe, oos_sharpe))

        top = np.argsort(is_sharpe)[::-1][:n_select]
        rand = rng.choice(n, size=n_select, replace=False)
        # Spula zwrotów OOS = równa waga wybranych strategii, okres po okresie.
        oos_selected.extend(oos_r[:, top].mean(axis=1).tolist())
        oos_random.extend(oos_r[:, rand].mean(axis=1).tolist())
        oos_all.extend(oos_r.mean(axis=1).tolist())

    sel = np.array(oos_selected)
    sh_sel = sharpe_ratio(sel)
    sh_rand = sharpe_ratio(np.array(oos_random))
    sh_all = sharpe_ratio(np.array(oos_all))
    # Wariancja prób = rozrzut Sharpe'ów strategii na PEŁNEJ próbce (proxy V
    # do statystyki ekstremów; N prób = liczba strategii).
    full_sharpes = np.array([sharpe_ratio(r[:, j]) for j in range(n)])
    var_trials = float(full_sharpes.var(ddof=1)) if n > 1 else 0.0
    dsr = deflated_sharpe_ratio(sel, n_trials=n, variance_trials=var_trials)

    valid_corrs = [c for c in rank_corrs if not np.isnan(c)]
    mean_corr = float(np.mean(valid_corrs)) if valid_corrs else float("nan")

    return ReselectionResult(
        n_folds=len(folds),
        n_strategies=n,
        is_oos_rank_corr=mean_corr,
        oos_sharpe_selected=sh_sel,
        oos_sharpe_random=sh_rand,
        oos_sharpe_all=sh_all,
        deflated_sharpe=dsr,
        selected_beats_random=sh_sel > sh_rand,
    )
