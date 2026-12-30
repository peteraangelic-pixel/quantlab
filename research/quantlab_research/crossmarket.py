"""Cechy międzyrynkowe (Etap 3): czy makro-sygnał WYPRZEDZA złoto?

Port lead-lag + Granger z gold-ai-trader (src/analysis/lead_lag.py, granger.py),
odcięty od jego `src.config`. Bada, czy przeszłe zmiany DXY/VIX/rentowności
poprawiają prognozę zwrotów złota.

Metodologia (uczciwa):
- Wejście MUSI być stacjonarne (zwroty/różnice, nie poziomy) — korelacja
  poziomów dwóch trendujących szeregów to klasyczna korelacja pozorna.
- DODATNI lag k = sygnał sprzed k dni koreluje z dzisiejszym zwrotem złota
  (sygnał prowadzi). Lag 0 NIE jest handlowalny (równoczesny).
- Granger != przyczynowość ekonomiczna; to test poprawy prognozy. Wiele
  testów naraz (sygnały x lagi) = problem wielokrotnych porównań — p-value
  traktować jako ranking, nie dowód. Finalne wagi wymagają walk-forward OOS.
"""

from __future__ import annotations

import warnings
from typing import Literal

import pandas as pd

# Granica reżimu (koniec ery zerowych stóp / szok inflacyjny ~2022). Do
# analizy stabilności sygnału w podokresach.
REGIME_SPLIT_DATE = "2022-01-01"

TransformMethod = Literal["diff", "log_return", "none"]


def to_stationary(series: pd.Series, method: TransformMethod) -> pd.Series:
    """Poziomy -> przyrosty. 'diff' dla stóp/indeksów w %, 'log_return' dla cen."""
    if method == "diff":
        return series.diff().dropna()
    if method == "log_return":
        import numpy as np

        return pd.Series(
            np.log(series / series.shift(1)), index=series.index, name=series.name
        ).dropna()
    if method == "none":
        return series
    raise ValueError(f"nieznana transformacja: {method}")


def align(signal: pd.Series, target: pd.Series) -> pd.DataFrame:
    """Inner join po datach (wspólne dni notowań), bez wypełniania braków."""
    frame = pd.concat({"signal": signal, "target": target}, axis=1, join="inner")
    return frame.dropna()


def lead_lag_correlation(
    signal: pd.Series,
    target: pd.Series,
    max_lag: int = 30,
    min_observations: int = 100,
) -> pd.DataFrame:
    """Tabela lag -> korelacja Pearsona. Dodatni lag = sygnał prowadzi złoto.

    Kolumny: lag, corr, n (liczba par obserwacji)."""
    aligned = align(signal, target)
    if len(aligned) < min_observations:
        raise ValueError(
            f"tylko {len(aligned)} wspólnych obserwacji "
            f"(minimum {min_observations}) — za mało danych"
        )
    rows = []
    for lag in range(-max_lag, max_lag + 1):
        shifted = aligned["signal"].shift(lag)
        pair = pd.concat([shifted, aligned["target"]], axis=1).dropna()
        rows.append(
            {
                "lag": lag,
                "corr": pair.iloc[:, 0].corr(pair.iloc[:, 1]),
                "n": len(pair),
            }
        )
    return pd.DataFrame(rows)


def best_positive_lag(lead_lag_table: pd.DataFrame) -> dict:
    """Najsilniejsza |korelacja| przy lag >= 1 (jedyne potencjalnie handlowalne).

    Zwraca {'lag', 'corr', 'n'}."""
    positive = lead_lag_table[lead_lag_table["lag"] >= 1]
    row = positive.loc[positive["corr"].abs().idxmax()]
    return {"lag": int(row["lag"]), "corr": float(row["corr"]), "n": int(row["n"])}


def subperiod_stability(
    signal: pd.Series,
    target: pd.Series,
    split_date: str = REGIME_SPLIT_DATE,
    max_lag: int = 30,
    min_observations: int = 100,
) -> dict[str, pd.DataFrame]:
    """Lead-lag osobno przed i po split_date (zmiana reżimu ~2022).

    Sygnał stabilny = podobny znak/siła korelacji w obu podokresach."""
    split = pd.Timestamp(split_date, tz=signal.index.tz)
    result: dict[str, pd.DataFrame] = {}
    for name, sig, tgt in (
        ("pre", signal[signal.index < split], target[target.index < split]),
        ("post", signal[signal.index >= split], target[target.index >= split]),
    ):
        result[name] = lead_lag_correlation(
            sig, tgt, max_lag=max_lag, min_observations=min_observations
        )
    return result


def granger_pvalues(
    signal: pd.Series,
    target: pd.Series,
    max_lag: int = 5,
) -> dict[int, float]:
    """p-value (ssr_ftest) hipotezy 'signal NIE Granger-powoduje target' dla
    lagów 1..max_lag. Niskie p = przeszłość sygnału pomaga prognozować target."""
    from statsmodels.tsa.stattools import grangercausalitytests

    aligned = align(signal, target)
    # grangercausalitytests: kol. 1 = prognozowana (target), kol. 2 = kandydat
    # na przyczynę (signal).
    data = aligned[["target", "signal"]].to_numpy()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        # statsmodels >= 0.14.6 usunęło `verbose`; starsze wymagają go? Nie —
        # było opcjonalne. Próbujemy nowego API, fallback na wywołanie bez it.
        try:
            results = grangercausalitytests(data, maxlag=max_lag, verbose=False)
        except TypeError:
            results = grangercausalitytests(data, maxlag=max_lag)
    return {lag: float(res[0]["ssr_ftest"][1]) for lag, res in results.items()}


def granger_both_directions(
    signal: pd.Series,
    target: pd.Series,
    max_lag: int = 5,
) -> dict[str, dict[int, float]]:
    """Test w obu kierunkach. Wiarygodny sygnał prowadzący: niskie p dla
    signal->target i wysokie dla target->signal (brak sprzężenia zwrotnego)."""
    return {
        "signal_to_target": granger_pvalues(signal, target, max_lag=max_lag),
        "target_to_signal": granger_pvalues(target, signal, max_lag=max_lag),
    }
