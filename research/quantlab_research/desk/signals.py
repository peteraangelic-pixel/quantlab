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


def trail_stop(momentum_bars: int = 5, trail_pct: float = 0.010, weight: float = 0.5):
    """Wejście w kierunku pędu, wyjście trailing-stoppem (@evanmori).

    Stan (ekstremum od wejścia) trzymamy w domknięciu — fabryka tworzy
    świeżą instancję na każdy run/fold, więc determinizm jest zachowany.
    Wyjście to ZAWSZE waga 0 (spłaszczenie), nigdy odwrócenie.
    """

    def strat(ctx: SignalContext) -> Signal:
        state = getattr(strat, "_state", None)
        if state is None:
            state = {"side": 0.0, "ext": float("nan")}
            strat._state = state  # noqa: SLF001 — celowo, patrz docstring
        bars = ctx.bars
        n = bars.height
        if n < momentum_bars + 2:
            return Signal(None, "trail: rozgrzewka")
        base = float(bars["close"][n - 1 - momentum_bars])
        roc = ctx.price / base - 1.0 if base > 0 else 0.0

        if state["side"] == 0.0:
            if roc > 0:
                state["side"], state["ext"] = 1.0, ctx.price
                return Signal(weight, f"trail: long (roc{momentum_bars}={roc:+.3%})",
                              meta={"roc": roc})
            if roc < 0:
                state["side"], state["ext"] = -1.0, ctx.price
                return Signal(-weight, f"trail: short (roc{momentum_bars}={roc:+.3%})",
                              meta={"roc": roc})
            return Signal(None, "trail: bez pędu")

        # w pozycji: aktualizuj ekstremum, sprawdzaj retracement
        side = state["side"]
        ext = state["ext"]
        state["ext"] = max(ext, ctx.price) if side > 0 else min(ext, ctx.price)
        retrace = (state["ext"] - ctx.price) / state["ext"] if side > 0 else \
                  (ctx.price - state["ext"]) / state["ext"]
        if retrace >= trail_pct:
            state["side"], state["ext"] = 0.0, float("nan")
            return Signal(0.0, f"trail: stop {retrace:.2%} od ekstremum",
                          meta={"retrace": retrace})
        return Signal(None, f"trail: trzymaj (retrace {retrace:.2%})")

    return strat


def gap_fade(lookback: int = 15, gap_pct: float = 0.006, exit_bars: int = 10,
             weight: float = 0.35):
    """Fade impulsu: skok ≥ gap_pct w lookback świec → przeciwna strona.

    Odpowiednik „fade the opening gap" @evanmori przeniesiony na 1m krypto:
    pionowy ruch bez kontynuacji wraca do punktu startu częściej, niż
    kontynuuje — ale to HIPOTEZA do walidacji, nie reguła. Wyjście: gap
    domknięty, upływ exit_bars świec albo przeciwny sygnał pędu.
    """

    def strat(ctx: SignalContext) -> Signal:
        state = getattr(strat, "_state", None)
        if state is None:
            state = {"entry_bar": None, "start": float("nan"), "side": 0.0}
            strat._state = state  # noqa: SLF001
        bars = ctx.bars
        n = bars.height
        if n < lookback + 1:
            return Signal(None, "gapfade: rozgrzewka")
        start = float(bars["close"][n - 1 - lookback])
        gap = ctx.price / start - 1.0 if start > 0 else 0.0

        if state["entry_bar"] is None:
            if abs(gap) >= gap_pct:
                state["entry_bar"] = ctx.ts_ms
                state["start"] = start
                state["side"] = -1.0 if gap > 0 else 1.0
                w = weight * state["side"]
                return Signal(w, f"gapfade: fade gapu {gap:+.2%} → "
                              f"{'short' if gap > 0 else 'long'}", meta={"gap": gap})
            return Signal(None, f"gapfade: gap {gap:+.3%} poniżej progu")

        bars_in = 0
        for i in range(n - 1, -1, -1):
            if int(bars["ts_ms"][i]) <= state["entry_bar"]:
                break
            bars_in += 1
        closed = abs(ctx.price / state["start"] - 1.0) < gap_pct / 3.0
        if closed or bars_in >= exit_bars:
            reason = "gap domknięty" if closed else f"limit {bars_in} świec"
            state["entry_bar"], state["side"] = None, 0.0
            return Signal(0.0, f"gapfade: wyjście ({reason})", meta={"bars_in": bars_in})
        return Signal(None, f"gapfade: trzymaj ({bars_in}/{exit_bars})")

    return strat


def composite_vote(
    strategies: "list[tuple[object, float]] | None" = None, weight: float = 0.5,
    min_vol_ratio: "float | None" = None, trend_filter: bool = False,
):
    """Głosowanie kilku strategii: średnia ważona głosów (-1/0/+1).

    To NIE jest „AI" — to deterministyczny ensemble, przykład tego, jak desk
    łączy sygnały, zanim nastąpi walidacja.

    Filtry (@TheoShipsIt, bez dźwigni i bez magii):
    - `min_vol_ratio` — wymóg wolumenu: volume/vol_sma >= próg dla NOWEGO
      wejścia (w oryginale „VOLUME >= 2.5x avg 30m"); brak danych = brak
      wejścia (nie zgadujemy). Wyjścia/redukcje przechodzą zawsze.
    - `trend_filter` — głosy tylko W KIERUNKU trendu (ema_fast vs ema_slow
      na instrumencie; to PROXY filtra BTC — pełny cross-market z prawdziwą
      serią BTC liczy crossmarket.py).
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
            return Signal(None, "vote=" + "; ".join(parts[:3]), meta={"score": score})

        # filtry wiążą tylko NOWE wejścia / zwiększenie ekspozycji
        vote_dir = 1.0 if target > 0 else -1.0
        increases = vote_dir * ctx.position < 0 or (
            vote_dir * ctx.position == 0 and ctx.position == 0.0
        )
        if increases:
            if min_vol_ratio is not None:
                vol_sma = ctx.last("vol_sma") if "vol_sma" in ctx.ind else float("nan")
                vol = float(ctx.bars["volume"][-1])
                if vol_sma != vol_sma or vol_sma <= 0:
                    return Signal(None, "vote: filtr wolumenu — brak danych vol_sma "
                                         "(no data = no entry)", meta={"score": score})
                ratio = vol / vol_sma
                if ratio < min_vol_ratio:
                    return Signal(None, f"vote: filtr wolumenu {ratio:.2f}x < "
                                  f"{min_vol_ratio:.2f}x (TheoShipsIt)", meta={"score": score})
            if trend_filter:
                ef = ctx.last("ema_fast") if "ema_fast" in ctx.ind else float("nan")
                es = ctx.last("ema_slow") if "ema_slow" in ctx.ind else float("nan")
                if ef != ef or es != es:
                    return Signal(None, "vote: filtr trendu — brak danych EMA "
                                         "(no data = no entry)", meta={"score": score})
                if vote_dir > 0 and ef < es:
                    return Signal(None, "vote: filtr trendu — long pod EMA slow "
                                         "(trend proxy)", meta={"score": score})
                if vote_dir < 0 and ef > es:
                    return Signal(None, "vote: filtr trendu — short nad EMA slow "
                                         "(trend proxy)", meta={"score": score})
        return Signal(target, "vote=" + "; ".join(parts[:3]),
                      meta={"score": score})

    return strat


STRATEGIES = {
    "buy_and_hold": buy_and_hold,
    "rsi": rsi_mean_reversion,
    "macd": macd_momentum,
    "dual_ema": dual_ema_trend,
    "donchian": donchian_breakout,
    "trail_stop": trail_stop,
    "gap_fade": gap_fade,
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
