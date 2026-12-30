"""Risk manager — limity w JAVIE kodzie, nie w promptcie (DESK.md).

Odpowiednik „osoby, której AI nie może dotknąć": desk przyjmuje sygnał
od strategii/modelu, ale wypuści go dopiero po zatwierdzeniu przez
RiskManager. Limity są z góry pesymistyczne.

`max_position_pct` domyślnie 0.5 — „połowa modelu", żeby pojedynczy
sygnał nie mógł zainstalować całego konta. `max_position_units` i
`max_notional` są absolutnymi płotami (opcjonalnymi).

Kill switch: jeden flag, który może postawić człowiek, desk ALBO risk.
Po tripie desk nie otwiera nowych pozycji, aż do `resume()`.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RiskLimits:
    max_position_pct: float = 0.5
    max_position_units: "float | None" = None  # absolutny płot w jednostkach
    max_notional: "float | None" = None  # absolutny płot w walucie kwotowania
    max_daily_loss_pct: float = 0.05
    max_drawdown_pct: float = 0.15
    max_orders_per_hour: int = 120
    kill_switch: bool = False


@dataclass
class RiskDecision:
    allowed: bool
    reason: str
    clamped_weight: float | None
    would_trade: bool = False


def _position_weight(position: float, equity: float, price: float) -> float:
    if equity <= 0 or price <= 0:
        return 0.0
    return position * price / equity


class RiskManager:
    def __init__(self, limits: RiskLimits, starting_cash: float = 10_000.0):
        self.limits = limits
        self.starting_cash = starting_cash
        self.peak_equity = starting_cash
        self.day_start_equity = starting_cash
        self.current_day: "int | None" = None
        self.recent_orders_ms: list[int] = []
        self.tripped_reason: "str | None" = None

    def roll_day(self, ts_ms: int, equity: float) -> None:
        day = ts_ms // 86_400_000
        if self.current_day != day:
            self.current_day = day
            self.day_start_equity = equity

    def trip(self, reason: str) -> None:
        self.limits.kill_switch = True
        self.tripped_reason = reason

    def resume(self) -> None:
        self.limits.kill_switch = False
        self.tripped_reason = None

    def check(
        self,
        target_weight: "float | None",
        price: float,
        ts_ms: int,
        position: float,
        equity: float,
    ) -> RiskDecision:
        """Zwaliduj WAGĘ sygnału i zwróć BEZPIECZNĄ wagę docelową."""
        if price <= 0 or equity <= 0:
            return RiskDecision(False, "cena/equity <= 0", target_weight)
        self.peak_equity = max(self.peak_equity, equity)
        self.roll_day(ts_ms, equity)

        if self.limits.kill_switch:
            return RiskDecision(
                False,
                f"KILL SWITCH: {self.tripped_reason or 'ręczny'}",
                None,
            )

        if self.day_start_equity > 0:
            daily = (equity - self.day_start_equity) / self.day_start_equity
            if daily <= -self.limits.max_daily_loss_pct:
                self.trip(f"dzienna strata {daily:.2%} <= -{self.limits.max_daily_loss_pct:.0%}")
                return RiskDecision(False, self.tripped_reason or "daily loss", None)

        if self.peak_equity > 0:
            dd = (self.peak_equity - equity) / self.peak_equity
            if dd >= self.limits.max_drawdown_pct:
                self.trip(f"drawdown {dd:.2%} >= {self.limits.max_drawdown_pct:.0%}")
                return RiskDecision(False, self.tripped_reason or "drawdown", None)

        current_w = _position_weight(position, equity, price)
        if target_weight is None or abs(target_weight - current_w) < 1e-12:
            return RiskDecision(True, "brak sygnału / brak zmiany", current_w)

        # 1) płot procentowy (ułamek equity)
        w = max(-self.limits.max_position_pct, min(self.limits.max_position_pct, target_weight))

        # 2) płot jednostek
        units = w * equity / price
        if self.limits.max_position_units is not None:
            units = max(
                -self.limits.max_position_units, min(self.limits.max_position_units, units)
            )

        # 3) płot notionalny
        if self.limits.max_notional is not None:
            max_units = self.limits.max_notional / price
            units = max(-max_units, min(max_units, units))

        w = units * price / equity
        if abs(w - current_w) < 1e-12:
            return RiskDecision(True, "sygnał zklampowany do 0 zmian", current_w)

        # 4) limit częstotliwości zleceń
        cutoff = ts_ms - 3_600_000
        self.recent_orders_ms = [t for t in self.recent_orders_ms if t >= cutoff]
        if len(self.recent_orders_ms) >= self.limits.max_orders_per_hour:
            return RiskDecision(False, "limit zleceń/h", current_w)

        self.recent_orders_ms.append(ts_ms)
        return RiskDecision(True, "OK", w, would_trade=True)

    def snapshot(self, equity: float) -> dict:
        self.peak_equity = max(self.peak_equity, equity)
        dd = (self.peak_equity - equity) / self.peak_equity if self.peak_equity > 0 else 0.0
        daily = (
            (equity - self.day_start_equity) / self.day_start_equity
            if self.day_start_equity > 0
            else 0.0
        )
        return {
            "kill_switch": self.limits.kill_switch,
            "tripped_reason": self.tripped_reason,
            "peak_equity": self.peak_equity,
            "day_start_equity": self.day_start_equity,
            "drawdown": dd,
            "daily_pnl_pct": daily,
            "limits": {
                "max_position_pct": self.limits.max_position_pct,
                "max_position_units": self.limits.max_position_units,
                "max_notional": self.limits.max_notional,
                "max_daily_loss_pct": self.limits.max_daily_loss_pct,
                "max_drawdown_pct": self.limits.max_drawdown_pct,
                "max_orders_per_hour": self.limits.max_orders_per_hour,
            },
        }
