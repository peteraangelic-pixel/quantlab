"""Metryki i portfel — odpowiednik QuantStats + skfolio w jednym miejscu.

Ważne: to NIE jest biblioteka „optymalizująca zyski". To narzędzia do
uczciwej oceny: Sharpe, drawdown, expectancy, korelacje i wagi z
ograniczeniami. Opcjonalnie, po zainstalowaniu `quantstats`/`skfolio`,
`report` potrafi wygenerować ich raporty obok własnych.
"""

from __future__ import annotations

import numpy as np


def returns_from_equity(equity) -> np.ndarray:
    eq = np.asarray(equity, dtype=float)
    if len(eq) < 2:
        return np.array([], dtype=float)
    return np.diff(eq) / eq[:-1]


def max_drawdown(equity) -> float:
    eq = np.asarray(equity, dtype=float)
    if len(eq) == 0:
        return 0.0
    peak = np.maximum.accumulate(eq)
    dd = (peak - eq) / peak
    return float(dd.max()) if len(dd) else 0.0


def drawdown_series(equity) -> np.ndarray:
    eq = np.asarray(equity, dtype=float)
    peak = np.maximum.accumulate(eq)
    return (peak - eq) / peak


def metrics(returns, periods_per_year: float = 252.0) -> dict:
    """Metryki po urodzach. `periods_per_year` = liczba świec w roku."""
    r = np.asarray(returns, dtype=float)
    if len(r) == 0:
        return {
            "n_periods": 0,
            "total_return": 0.0,
            "sharpe": 0.0,
            "sortino": 0.0,
            "max_drawdown": 0.0,
            "volatility": 0.0,
            "win_rate": 0.0,
            "expectancy": 0.0,
        }
    mean = float(np.mean(r))
    sd = float(np.std(r, ddof=1)) if len(r) > 1 else 0.0
    downside = r[r < 0]
    dsd = float(np.std(downside, ddof=1)) if len(downside) > 1 else 0.0
    total = float(np.prod(1.0 + r) - 1.0)
    years = len(r) / periods_per_year
    cagr = float((1.0 + total) ** (1.0 / years) - 1.0) if years > 0 and total > -1 else 0.0
    wins = r[r > 0]
    losses = r[r < 0]
    win_rate = float(len(wins) / len(r)) if len(r) else 0.0
    avg_win = float(np.mean(wins)) if len(wins) else 0.0
    avg_loss = float(np.mean(losses)) if len(losses) else 0.0
    expectancy = win_rate * avg_win + (1.0 - win_rate) * avg_loss
    sharpe = (mean / sd * np.sqrt(periods_per_year)) if sd > 0 else 0.0
    sortino = (mean / dsd * np.sqrt(periods_per_year)) if dsd > 0 else 0.0
    eq = np.cumprod(1.0 + r)
    mdd = max_drawdown(eq)
    calmar = (cagr / mdd) if mdd > 0 else 0.0
    return {
        "n_periods": int(len(r)),
        "total_return": total,
        "cagr": cagr,
        "sharpe": float(sharpe),
        "sortino": float(sortino),
        "max_drawdown": mdd,
        "calmar": calmar,
        "volatility": float(sd * np.sqrt(periods_per_year)),
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "expectancy": float(expectancy),
        "skew": float(_skew(r)),
        "n_wins": int(len(wins)),
        "n_losses": int(len(losses)),
    }


def _skew(r: np.ndarray) -> float:
    if len(r) < 3:
        return 0.0
    m = np.mean(r)
    s = np.std(r, ddof=1)
    if s == 0:
        return 0.0
    return float(np.mean(((r - m) / s) ** 3))


def weights(returns_matrix, method: str = "inv_vol", max_weight: float = 0.5) -> np.ndarray:
    """Wagi portfela strategii (kolumny = strategie). Sum = 1.

    inv_vol: odwrotna zmienność; equal: równy; min_var: minimum variance
    (bez krótkich pozycji). Po obcięciu do `max_weight` nadwyżka jest
    proporcjonalnie rozdawana — bez wyboru „ulubionych".
    """
    r = np.asarray(returns_matrix, dtype=float)
    if r.ndim != 2 or r.shape[1] == 0:
        raise ValueError("returns_matrix musi być (T, N)")
    if r.shape[1] == 1:
        return np.array([1.0])

    if method == "equal":
        w = np.ones(r.shape[1]) / r.shape[1]
    elif method == "inv_vol":
        sd = np.std(r, axis=0, ddof=1)
        inv = np.where(sd > 0, 1.0 / np.where(sd == 0, 1e-12, sd), 0.0)
        w = inv / inv.sum() if inv.sum() > 0 else np.ones(r.shape[1]) / r.shape[1]
    elif method == "min_var":
        cov = np.cov(r, rowvar=False)
        if np.isnan(cov).any():
            cov = np.zeros_like(cov)
        try:
            inv = np.linalg.pinv(cov)
            ones = np.ones(r.shape[1])
            w = inv @ ones / float(ones @ inv @ ones)
            w = np.clip(w, 0.0, None)
            w = w / w.sum() if w.sum() > 0 else np.ones(r.shape[1]) / r.shape[1]
        except np.linalg.LinAlgError:
            w = np.ones(r.shape[1]) / r.shape[1]
    else:
        raise ValueError(f"nieznana metoda {method!r}")

    # Proporcjonalne ucięcie do max_weight.
    for _ in range(20):
        over = w > max_weight + 1e-12
        if not over.any():
            break
        excess = float((w[over] - max_weight).sum())
        w[over] = max_weight
        under = ~over
        if not under.any():
            break
        room = max_weight - w[under]
        if room.sum() <= 0:
            break
        w[under] += excess * room / room.sum()
    return w / w.sum()


def correlation_matrix(returns_matrix) -> np.ndarray:
    r = np.asarray(returns_matrix, dtype=float)
    if r.ndim != 2 or r.shape[1] == 0:
        return np.array([])
    return np.corrcoef(r, rowvar=False)


def turnover(trades: list[dict]) -> float:
    """Suma |qty| / liczba okresów — do raportu kosztów."""
    if not trades:
        return 0.0
    return float(sum(abs(t.get("qty", 0.0)) for t in trades))
