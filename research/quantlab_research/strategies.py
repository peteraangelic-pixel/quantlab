"""Strategie referencyjne — do WALIDACJI backtestera, nie do zarabiania.

Kryteria wyjścia Etapu 1 (ROADMAP): strategia losowa ma tracić dokładnie
koszty, buy&hold ma odtwarzać ruch ceny. Te dwie funkcje są właśnie tym.
"""

from __future__ import annotations

import random

from .backtest import Strategy


def buy_and_hold(lots: float = 1.0) -> Strategy:
    """Kupuje `lots` na pierwszym ticku i trzyma (zamknięcie robi
    force_close silnika na końcu przebiegu)."""

    def strategy(tick: dict, position: float) -> float | None:
        return lots if position == 0.0 else None

    return strategy


def random_flipper(
    lots: float = 1.0, flip_prob: float = 0.01, seed: int = 0
) -> Strategy:
    """Z prawdopodobieństwem `flip_prob` na tick losuje nową pozycję
    z {-lots, 0, +lots}. Zero informacji o cenie → zerowy oczekiwany
    zysk brutto; netto musi zostać dokładnie -koszty."""

    rng = random.Random(seed)

    def strategy(tick: dict, position: float) -> float | None:
        if rng.random() < flip_prob:
            return rng.choice((-lots, 0.0, lots))
        return None

    return strategy
