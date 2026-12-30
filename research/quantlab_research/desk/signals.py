"""Strategie sygnałowe — baseline badawczy, nie „magiczne" formuły.

Strategia zwraca WAGĘ pozycji (ułamek kapitału, -1..+1), a NIE liczbę
jednostek. To rozmiarowanie robi Desk (SIZER): `units = waga * equity /
cena`, potem RiskManager klampuje. Dzięki temu strategia jest niezależna
od wielkości konta, a `max_position_pct` w risk.py pilnuje „połowy modelu".

Każda strategia to funkcja `(SignalContext) -> Signal`. Nie ma look-ahead:
operujemy na zamkniętych świecach i wskaźnikach z `indicators`.

Honorowy beef: te strategie służą do demonstracji desku i pipeline'u.
Ranking strategii robią walk-forward i deflated Sharpe (DECISIONS.md).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import polars as pl

from .indicators import last_valid


@dataclass
class SignalContext:
    """Migawka dla strategii na zamknięciu świecy."""

    ts_ms: int
    symbol: str
    price: float
    bars: pl.DataFrame
    ind: dict[str, "object"]
    position: float = 0.0
    equity: float = 0.0
    cash: float = 0.0

    def last(self, name: str, default: float = float("nan")) -> float:
        return last_valid(self.ind[name], default)  # type: ignore[arg-type]


@dataclass
class Signal:
    target_weight: "float | None"  # ułamek equity; None = bez zmian
    reason: str
    fair_value: "float | None" = None
    meta: dict = field(default_factory=dict)


def buy_and_hold(weight: float = 1.0):
    """Long od startu, trzymaj (baseline „benchmark")."""

    def strat(ctx: SignalContext) -> Signal:
        w = weight if ctx.position == 0.0 else None
        return Signal(w, f"buy&hold: {weight:.0%} equity, trzymaj")

    return strat


def rsi_mean_reversion(
    period: int = 14, lower: float = 30.0, upper: float = 70.0, weight: float = 0.5
):
    """Kup wyprzedanie, sprzedaj wykupienie (cel: średnia z okresu)."""

    def strat(ctx: SignalContext) -> Signal:
        r = ctx.last("rsi")
        mid = ctx.last("bb_mid", ctx.price)
        if r != r:  # NaN
            return Signal(None, "rsi: brak rozgrzewki")
        if r <= lower and ctx.position <= 0.0:
            return Signal(
                weight,
                f"rsi={r:.1f} <= {lower} → long {weight:.0%} equity",
                fair_value=mid,
                meta={"rsi": r},
            )
        if r >= upper and ctx.position >= 0.0:
            return Signal(
                -weight,
                f"rsi={r:.1f} >= {upper} → short {weight:.0%} equity",
                fair_value=mid,
                meta={"rsi": r},
            )
        return Signal(None, f"rsi={r:.1f} w strefie neutrum", meta={"rsi": r})

    return strat


def macd_momentum(weight: float = 0.5):
    """Histogram MACD > 0 → long, < 0 → short."""

    def strat(ctx: SignalContext) -> Signal:
        h = ctx.last("macd_hist")
        if h != h:
            return Signal(None, "macd: brak rozgrzewki")
        if h > 0 and ctx.position <= 0.0:
            return Signal(weight, f"macd_hist={h:+.5f} > 0 → long", meta={"hist": h})
        if h < 0 and ctx.position >= 0.0:
            return Signal(-weight, f"macd_hist={h:+.5f} < 0 → short", meta={"hist": h})
        return Signal(None, f"macd_hist={h:+.5f} bez zmiany", meta={"hist": h})

    return strat


def dual_ema_trend(fast: int = 12, slow: int = 26, weight: float = 0.5):
    """EMA fast ponad EMA slow → long, pod nią → short."""

    def strat(ctx: SignalContext) -> Signal:
        ef = ctx.last("ema_fast")
        es = ctx.last("ema_slow")
        if ef != ef or es != es:
            return Signal(None, "ema: brak rozgrzewki")
        if ef > es and ctx.position <= 0.0:
            return Signal(weight, f"ema{fast}>{slow} → long", meta={"spread": ef - es})
        if ef < es and ctx.position >= 0.0:
            return Signal(-weight, f"ema{fast}<{slow} → short", meta={"spread": ef - es})
        return Signal(None, "ema: brak nowego sygnału")

    return strat


def donchian_breakout(period: int = 20, weight: float = 0.5):
    """Przebicie kanału Donchiana → trend following."""

    def strat(ctx: SignalContext) -> Signal:
        up = ctx.last("donchian_upper")
        lo = ctx.last("donchian_lower")
        if up != up or lo != lo:
            return Signal(None, "donchian: brak rozgrzewki")
        if ctx.price > up and ctx.position <= 0.0:
            return Signal(weight, f"close > DN{period} → long", meta={"up": up})
        if ctx.price < lo and ctx.position >= 0.0:
            return Signal(-weight, f"close < DN{period} → short", meta={"lo": lo})
        return Signal(None, "donchian: w kanał")

    return strat


def composite_vote(
    strategies: "list[tuple[object, float]] | None" = None, weight: float = 0.5
):
    """Głosowanie kilku strategii: średnia ważona głosów (-1/0/+1).

    To NIE jest „AI" — to deterministyczny ensemble, przykład tego, jak desk
    łączy sygnały, zanim nastąpi walidacja.
    """

    if strategies is None:
        strategies = [
            (rsi_mean_reversion(), 0.3),
            (macd_momentum(), 0.4),
            (donchian_breakout(), 0.3),
        ]

    def strat(ctx: SignalContext) -> Signal:
        score = 0.0
        wsum = 0.0
        parts = []
        for fn, w in strategies:
            sig = fn(ctx)
            vote = 0.0 if sig.target_weight is None else (
                1.0 if sig.target_weight > 0 else -1.0
            )
            score += w * vote
            wsum += w
            parts.append(sig.reason)
        score /= max(wsum, 1e-9)
        if score > 0.33:
            target = weight
        elif score < -0.33:
            target = -weight
        else:
            target = None
        return Signal(target, "vote=" + "; ".join(parts[:3]), meta={"score": score})

    return strat


STRATEGIES = {
    "buy_and_hold": buy_and_hold,
    "rsi": rsi_mean_reversion,
    "macd": macd_momentum,
    "dual_ema": dual_ema_trend,
    "donchian": donchian_breakout,
    "vote": composite_vote,
}


def make_strategy(name: "str | Callable", params: "dict | None" = None):
    """Fabryka strategii po nazwie (CLI/MCP).

    `name` może być też gotową fabryką (callable) — wtedy przechodzi bez
    zmian (tak podpinają się strategie mikrostrukturalne z learning.py).
    """
    if callable(name):
        return name
    if name not in STRATEGIES:
        raise ValueError(f"nieznana strategia {name!r}; dostępne: {sorted(STRATEGIES)}")
    params = dict(params or {})
    return STRATEGIES[name](**params)
