"""Strategie referencyjne i pierwsza PARAMETRYZOWANA rodzina agentów.

buy_and_hold / random_flipper: mierniki do walidacji backtestera (Etap 1).
trend_follower: rodzina agentów o różnych "osobowościach" (odwaga wejścia,
cierpliwość trzymania) — materiał do selekcji walk-forward i ewolucji
(Etap 4). Osie parametrów to zarazem naturalne osie behawioralne pod
MAP-Elites (częstotliwość handlu, czas trzymania).
"""

from __future__ import annotations

import random
from collections import deque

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


def trend_follower(
    lots: float = 1.0,
    lookback_ms: int = 5_000,
    enter_bp: float = 2.0,
    trail_bp: float = 2.0,
    max_hold_ms: int = 60_000,
    cooldown_ms: int = 0,
) -> Strategy:
    """Agent trendowy o regulowanej "osobowości".

    Wejście (odwaga): gdy mid zmienił się o >= `enter_bp` punktów bazowych
    w oknie `lookback_ms`, wchodzi W KIERUNKU ruchu.
    Wyjście (cierpliwość): trailing stop — zamyka, gdy mid cofnie się o
    `trail_bp` bp od najkorzystniejszego poziomu od wejścia; albo po
    `max_hold_ms` trzymania. Po wyjściu `cooldown_ms` pauzy (bez niej
    agent wszedłby z powrotem na tym samym impulsie).

    Mały trail_bp = tchórz (ucieka przy pierwszym drgnięciu w dół zysku);
    duży = odważny (siedzi w trendzie, oddaje więcej na końcu). Dokładnie
    oś "czasem 10 s dłużej znaczy więcej" — którą osobnik ma wpisaną w
    parametry, a selekcja walk-forward ocenia, czy istnieje wartość
    optymalna PO KOSZTACH.
    """
    window: deque[tuple[int, float]] = deque()
    st = {"bid": None, "ask": None, "peak": 0.0, "entry_ts": 0, "pause_until": 0}

    def strategy(tick: dict, position: float) -> float | None:
        if tick.get("bid") is not None:
            st["bid"] = tick["bid"]
        if tick.get("ask") is not None:
            st["ask"] = tick["ask"]
        if st["bid"] is None or st["ask"] is None:
            return None
        ts = tick["recv_ts_ms"]
        mid = (st["bid"] + st["ask"]) / 2
        window.append((ts, mid))
        while window and window[0][0] < ts - lookback_ms:
            window.popleft()

        if position == 0.0:
            if ts < st["pause_until"]:
                return None
            ref = window[0][1]
            mom_bp = (mid - ref) / ref * 1e4
            if abs(mom_bp) >= enter_bp:
                st["peak"] = mid
                st["entry_ts"] = ts
                return (lots if mom_bp > 0 else -lots)
            return None

        # W pozycji: śledzimy najkorzystniejszy mid i cofnięcie od niego.
        if position > 0:
            st["peak"] = max(st["peak"], mid)
            adverse_bp = (st["peak"] - mid) / mid * 1e4
        else:
            st["peak"] = min(st["peak"], mid)
            adverse_bp = (mid - st["peak"]) / mid * 1e4
        if adverse_bp >= trail_bp or ts - st["entry_ts"] >= max_hold_ms:
            st["pause_until"] = ts + cooldown_ms
            return 0.0
        return None

    return strategy
