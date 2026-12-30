"""Deflated Sharpe Ratio i pokrewne (Bailey & López de Prado 2014) — obrona
przed przeceną wyników z wielokrotnych porównań (Etap 5 / werdykt Etapu 2).

Problem projektu, wielokrotnie potwierdzony: przy N testowanych agentach
najlepszy Sharpe jest zawyżony przez samą statystykę ekstremów (best-of-N
losowych agentów wygląda świetnie in-sample, corr rang IS↔OOS ≈ 0). DSR
odpowiada na pytanie: jakie jest prawdopodobieństwo, że PRAWDZIWY Sharpe > 0,
po uwzględnieniu (a) liczby prób N, (b) długości próbki T, (c) skośności i
kurtozy zwrotów (grube ogony zawyżają zwykły Sharpe).

Cały moduł liczy Sharpe PER OKRES (nie annualizowany) — statystyki PSR/DSR
wymagają spójności z długością próbki T (liczbą zwrotów). Annualizację rób
osobno tylko do prezentacji.

Referencje wzorów: Bailey, López de Prado, "The Deflated Sharpe Ratio:
Correcting for Selection Bias, Backtest Overfitting and Non-Normality" (2014).
"""

from __future__ import annotations

import math

import numpy as np
from scipy.stats import kurtosis, norm, skew

EULER_MASCHERONI = 0.5772156649015329


def sharpe_ratio(returns: np.ndarray) -> float:
    """Sharpe per okres = mean/std (ddof=1). Zwroty nadwyżkowe zakłada się
    już policzone (odejmij stopę wolną od ryzyka wcześniej, jeśli trzeba)."""
    r = np.asarray(returns, dtype=float)
    sd = r.std(ddof=1)
    if sd == 0:
        return 0.0
    return float(r.mean() / sd)


def probabilistic_sharpe_ratio(
    returns: np.ndarray,
    benchmark_sr: float = 0.0,
    observed_sr: float | None = None,
) -> float:
    """PSR: P(prawdziwy Sharpe > benchmark_sr) przy obserwowanym Sharpe,
    skorygowana o skośność i kurtozę zwrotów oraz długość próbki.

    PSR = Φ[ (SR - SR*)·√(T-1) / √(1 - γ3·SR + ((γ4-1)/4)·SR²) ]
    gdzie γ3 = skośność, γ4 = kurtoza (NIE nadwyżkowa; normalny rozkład = 3).
    """
    r = np.asarray(returns, dtype=float)
    t = len(r)
    if t < 2:
        return float("nan")
    sr = observed_sr if observed_sr is not None else sharpe_ratio(r)
    g3 = float(skew(r, bias=False))
    g4 = float(kurtosis(r, fisher=False, bias=False))  # zwykła kurtoza (norm=3)
    denom = math.sqrt(max(1.0 - g3 * sr + ((g4 - 1.0) / 4.0) * sr**2, 1e-12))
    z = (sr - benchmark_sr) * math.sqrt(t - 1) / denom
    return float(norm.cdf(z))


def expected_max_sharpe(n_trials: int, variance_trials: float) -> float:
    """Oczekiwany MAKSYMALNY Sharpe z N niezależnych prób o zerowym prawdziwym
    Sharpe i wariancji estymat SR = variance_trials (statystyka ekstremów).

    SR* = √V · [ (1-γ)·Z⁻¹(1 - 1/N) + γ·Z⁻¹(1 - 1/(N·e)) ]
    To benchmark, który najlepszy z N agentów musi POBIĆ, żeby był realny."""
    if n_trials < 1:
        raise ValueError("n_trials musi być >= 1")
    if n_trials == 1:
        return 0.0
    v = math.sqrt(max(variance_trials, 0.0))
    a = norm.ppf(1.0 - 1.0 / n_trials)
    b = norm.ppf(1.0 - 1.0 / (n_trials * math.e))
    return float(v * ((1.0 - EULER_MASCHERONI) * a + EULER_MASCHERONI * b))


def deflated_sharpe_ratio(
    returns: np.ndarray,
    n_trials: int,
    variance_trials: float,
    observed_sr: float | None = None,
) -> float:
    """DSR = PSR liczona względem benchmarku SR* (oczekiwane maksimum z N prób).

    P(prawdziwy Sharpe > 0 | najlepszy z N agentów). Niskie DSR = wynik daje
    się wyjaśnić samą liczbą prób, nie realną przewagą. variance_trials =
    wariancja Sharpe'ów w całej badanej populacji agentów."""
    sr_star = expected_max_sharpe(n_trials, variance_trials)
    return probabilistic_sharpe_ratio(
        returns, benchmark_sr=sr_star, observed_sr=observed_sr
    )


def min_track_record_length(
    returns: np.ndarray,
    benchmark_sr: float = 0.0,
    confidence: float = 0.95,
    observed_sr: float | None = None,
) -> float:
    """Minimalna długość próbki (liczba okresów), przy której obserwowany
    Sharpe byłby istotnie > benchmark_sr na zadanym poziomie ufności.

    minTRL = 1 + [1 - γ3·SR + ((γ4-1)/4)·SR²]·(Z_α / (SR - SR*))²
    Jeśli SR <= benchmark, zwraca inf (nigdy nie osiągalne)."""
    r = np.asarray(returns, dtype=float)
    sr = observed_sr if observed_sr is not None else sharpe_ratio(r)
    if sr <= benchmark_sr:
        return float("inf")
    g3 = float(skew(r, bias=False))
    g4 = float(kurtosis(r, fisher=False, bias=False))
    z_alpha = norm.ppf(confidence)
    factor = 1.0 - g3 * sr + ((g4 - 1.0) / 4.0) * sr**2
    return float(1.0 + factor * (z_alpha / (sr - benchmark_sr)) ** 2)
