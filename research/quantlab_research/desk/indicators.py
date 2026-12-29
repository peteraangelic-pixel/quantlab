"""Wskaźniki techniczne (rola TA-Lib z posta) — numpy, z opcjonalnym TA-Lib.

Zasada: implementacja własna jest ZAWSZE dostępna (zero zależności
systemowych), a jeśli zainstalowany jest `ta-lib`, moduł potrafi policzyć
to samo przez TA-Lib i porównać (narzędzie do testów różnicowych).

Wszystkie funkcje zwracają tablice numpy o długości wejścia; przed
rozgrzewkiem (n < okres) są NaN — desk nigdy nie zamienia NaN na 0.
"""

from __future__ import annotations

import numpy as np
import polars as pl

try:  # opcjonalnie
    import talib  # type: ignore

    HAS_TALIB = True
except Exception:  # brak biblioteki C / wheela
    talib = None
    HAS_TALIB = False


def _a(x) -> np.ndarray:
    return np.asarray(x, dtype=float)


def _rolling(x: np.ndarray, n: int, fn) -> np.ndarray:
    """Rolling window bez pandas (fallback, O(n·m)); fn na oknie."""
    x = _a(x)
    out = np.full(len(x), np.nan)
    for i in range(n - 1, len(x)):
        w = x[i - n + 1 : i + 1]
        if np.isnan(w).any():
            continue
        out[i] = fn(w)
    return out


def sma(x, n: int) -> np.ndarray:
    """Średnia krocząca przez cumsum — O(n). Zakłada brak NaN w oknach."""
    x = _a(x)
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        c = np.concatenate(([0.0], np.cumsum(x)))
        out[n - 1 :] = (c[n:] - c[:-n]) / n
    return out


def stdev(x, n: int) -> np.ndarray:
    """Odchylenie kroczące (próbka, ddof=1) przez cumsum — O(n)."""
    x = _a(x)
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        c = np.concatenate(([0.0], np.cumsum(x)))
        s = np.concatenate(([0.0], np.cumsum(x * x)))
        mean = (c[n:] - c[:-n]) / n
        var = (s[n:] - s[:-n]) / n - mean * mean
        var = np.maximum(var, 0.0)
        out[n - 1 :] = np.sqrt(var * n / (n - 1))
    return out


def ema(x, n: int) -> np.ndarray:
    """Exponential moving average (seed = SMA pierwszych n)."""
    x = _a(x)
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    alpha = 2.0 / (n + 1.0)
    out[n - 1] = np.mean(x[:n])
    for i in range(n, len(x)):
        out[i] = alpha * x[i] + (1.0 - alpha) * out[i - 1]
    return out


def rsi(x, n: int = 14) -> np.ndarray:
    """RSI Wildera."""
    x = _a(x)
    out = np.full(len(x), np.nan)
    if len(x) < n + 1:
        return out
    delta = np.diff(x)
    gain = np.where(delta > 0, delta, 0.0)
    loss = np.where(delta < 0, -delta, 0.0)
    avg_gain = float(np.mean(gain[:n]))
    avg_loss = float(np.mean(loss[:n]))
    out[n] = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss) if avg_loss > 0 else 100.0
    for i in range(n + 1, len(x)):
        avg_gain = (avg_gain * (n - 1) + gain[i - 1]) / n
        avg_loss = (avg_loss * (n - 1) + loss[i - 1]) / n
        out[i] = (
            100.0 - 100.0 / (1.0 + avg_gain / avg_loss) if avg_loss > 0 else 100.0
        )
    return out


def macd(x, fast: int = 12, slow: int = 26, signal: int = 9):
    """Zwraca (macd, signal, histogram)."""
    x = _a(x)
    line = ema(x, fast) - ema(x, slow)
    # Signal liczony tylko na niepustych wartościach linii MACD.
    sig = np.full(len(x), np.nan)
    valid = ~np.isnan(line)
    idx = np.flatnonzero(valid)
    if len(idx) >= signal:
        sub = line[idx]
        s = ema(sub, signal)
        sig[idx] = s
    hist = line - sig
    return line, sig, hist


def true_range(high, low, close) -> np.ndarray:
    high, low, close = _a(high), _a(low), _a(close)
    pc = np.roll(close, 1)
    pc[0] = close[0]
    return np.maximum(high - low, np.maximum(np.abs(high - pc), np.abs(low - pc)))


def atr(high, low, close, n: int = 14) -> np.ndarray:
    """ATR Wildera."""
    tr = true_range(high, low, close)
    out = np.full(len(tr), np.nan)
    if len(tr) < n:
        return out
    out[n - 1] = np.mean(tr[:n])
    for i in range(n, len(tr)):
        out[i] = (out[i - 1] * (n - 1) + tr[i]) / n
    return out


def bollinger(x, n: int = 20, k: float = 2.0):
    """Zwraca (mid, upper, lower, bandwidth)."""
    mid = sma(x, n)
    sd = stdev(x, n)
    upper = mid + k * sd
    lower = mid - k * sd
    bw = (upper - lower) / mid
    return mid, upper, lower, bw


def zscore(x, n: int = 20) -> np.ndarray:
    m = sma(x, n)
    sd = stdev(x, n)
    return (x - m) / sd


def donchian(high, low, n: int = 20):
    """Kanał Donchiana: (upper, lower), vectorized."""
    from numpy.lib.stride_tricks import sliding_window_view

    h, l = _a(high), _a(low)
    up = np.full(len(h), np.nan)
    lo = np.full(len(l), np.nan)
    if len(h) >= n:
        up[n - 1 :] = sliding_window_view(h, n).max(axis=1)
        lo[n - 1 :] = sliding_window_view(l, n).min(axis=1)
    return up, lo


def roc(x, n: int = 10) -> np.ndarray:
    x = _a(x)
    out = np.full(len(x), np.nan)
    if len(x) > n:
        out[n:] = (x[n:] - x[:-n]) / x[:-n]
    return out


def compute_indicators(df: pl.DataFrame) -> dict[str, np.ndarray]:
    """Zestaw wskaźników na ramce świec (kolumny open/high/low/close/volume).

    Klucze: ema_fast, ema_slow, rsi, macd, macd_signal, macd_hist, atr,
    bb_mid, bb_upper, bb_lower, bb_bw, donchian_upper, donchian_lower,
    vol_sma.
    """
    close = _a(df["close"])
    high = _a(df["high"])
    low = _a(df["low"])
    volume = _a(df["volume"]) if "volume" in df.columns else np.zeros(len(close))
    line, sig, hist = macd(close)
    bb_mid, bb_up, bb_lo, bb_bw = bollinger(close)
    dc_up, dc_lo = donchian(high, low)
    # Kanał bez bieżącej świecy (shift 1): close bieżącej porównujemy z
    # kanałem z n Poprzednich świec — inaczej close nigdy nie przebije
    # max(high) własnej świecy i breakout nie zadziała nigdy.
    dc_up[1:], dc_lo[1:] = dc_up[:-1].copy(), dc_lo[:-1].copy()
    dc_up[0], dc_lo[0] = np.nan, np.nan
    return {
        "ema_fast": ema(close, 12),
        "ema_slow": ema(close, 26),
        "rsi": rsi(close, 14),
        "macd": line,
        "macd_signal": sig,
        "macd_hist": hist,
        "atr": atr(high, low, close, 14),
        "bb_mid": bb_mid,
        "bb_upper": bb_up,
        "bb_lower": bb_lo,
        "bb_bw": bb_bw,
        "donchian_upper": dc_up,
        "donchian_lower": dc_lo,
        "vol_sma": sma(volume, 20),
    }


def last_valid(arr: np.ndarray, default: float = float("nan")) -> float:
    """Ostatnia nienna wartość tablicy (NaN = rozgrzewka nieukończona)."""
    a = _a(arr)
    valid = a[~np.isnan(a)]
    return float(valid[-1]) if len(valid) else default


def compute_indicators_talib(df: pl.DataFrame) -> dict[str, np.ndarray]:
    """To samo przez TA-Lib — do testów różnicowych, nie w pętli desku."""
    if not HAS_TALIB:
        raise RuntimeError("ta-lib nie jest zainstalowany")
    close = _a(df["close"])
    high = _a(df["high"])
    low = _a(df["low"])
    line, sig, hist = talib.MACD(close)
    bb_up, bb_mid, bb_lo = talib.BBANDS(close, timeperiod=20, nbdevup=2, nbdevdn=2)
    return {
        "ema_fast": talib.EMA(close, 12),
        "ema_slow": talib.EMA(close, 26),
        "rsi": talib.RSI(close, 14),
        "macd": line,
        "macd_signal": sig,
        "macd_hist": hist,
        "atr": talib.ATR(high, low, close, 14),
        "bb_mid": bb_mid,
        "bb_upper": bb_up,
        "bb_lower": bb_lo,
    }
