"""Chronologiczny walk-forward z embargiem (protokół anty-overfitting).

Foldy idą wyłącznie do przodu: trening na przeszłości, test na przyszłości,
a między nimi PRZERWA (embargo) >= horyzont etykiety — inaczej etykiety
z końca treningu zaglądają w okres testu (przeciek przez nakładające się
etykiety, López de Prado).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Fold:
    train: range  # indeksy wierszy (chronologicznie posortowanych!)
    test: range


def walk_forward(
    n_rows: int,
    train_size: int,
    test_size: int,
    embargo: int,
) -> list[Fold]:
    """Kroczące foldy: [train | embargo | test], przesuwane o test_size.

    embargo podaj >= horyzontu etykiety (w barach).
    """
    if train_size <= 0 or test_size <= 0 or embargo < 0:
        raise ValueError("train_size/test_size > 0, embargo >= 0")
    folds: list[Fold] = []
    start = 0
    while start + train_size + embargo + test_size <= n_rows:
        t_end = start + train_size
        s = t_end + embargo
        folds.append(Fold(train=range(start, t_end), test=range(s, s + test_size)))
        start += test_size
    return folds
