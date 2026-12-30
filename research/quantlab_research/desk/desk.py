"""Orchestrator desku: świeca → wskaźniki → sygnał → risk → broker → log.

Przepływ (dokładnie jak w cytowanym artykule, ale na naszych danych):

    prices → signal → backtest → position size → order → log → report → repeat

Desk jest DETERMINISTYCZNY: te same świece + ten sam seed strategii =
ten sam wynik. Słucha tylko zamkniętych świec; nie ma look-ahead.
Nie ma tu execution na giełdzie — tylko PaperBroker.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

import polars as pl

from . import portfolio
from .bars import Bar, bars_to_frame, parse_timeframe
from .broker import PaperBroker
from .indicators import compute_indicators, last_valid
from .memory_gate import LossMemory, entry_facts
from .risk import RiskDecision, RiskLimits, RiskManager
from .signals import SignalContext, make_strategy
from .store import JsonlStore, ParquetStore  # noqa: F401  (re-export)


@dataclass
class DeskConfig:
    symbol: str = "SYNTH"
    timeframe: str = "1m"
    starting_cash: float = 10_000.0
    fee_rate: float = 0.001
    slippage: float = 0.0002
    strategy: str = "rsi"
    strategy_params: dict = field(default_factory=dict)
    risk: RiskLimits = field(default_factory=RiskLimits)


def periods_per_year(timeframe: str) -> float:
    """Liczba świec w roku — do annualizacji Sharpe'a."""
    return 31_536_000_000.0 / float(parse_timeframe(timeframe))


def _sanitize(obj):
    """NaN → None (JSON/JS nie zna NaN; dashboard musi parsować snapshot)."""
    if isinstance(obj, float):
        return None if math.isnan(obj) else obj
    if isinstance(obj, dict):
        return {k: _sanitize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize(v) for v in obj]
    return obj


class Desk:
    def __init__(
        self,
        config: "DeskConfig | None" = None,
        store: "JsonlStore | None" = None,
        broker: "PaperBroker | object | None" = None,
        memory: "LossMemory | None" = None,
    ):
        self.config = config or DeskConfig()
        # Broker można podmienić (MakerBroker w HF Lab, TestnetBroker w demo);
        # interfejs: position/equity/snapshot/market_order (+ opcjonalnie
        # on_bar_close/flatten — patrz on_bar).
        self.broker = broker if broker is not None else PaperBroker(
            starting_cash=self.config.starting_cash,
            fee_rate=self.config.fee_rate,
            slippage=self.config.slippage,
        )
        self.risk = RiskManager(self.config.risk, self.config.starting_cash)
        self.strategy = make_strategy(self.config.strategy, self.config.strategy_params)
        self.store = store
        self.memory = memory  # pamięć strat: brama „memory can only say no"
        self.bars: list[dict] = []
        self.decisions: list[dict] = []
        self.equity_curve: list[dict] = []
        self._listeners: list[object] = []
        self._entry: "dict | None" = None  # otwarta pozycja: side/qty/vwap/facts
        self._fills_seen: int = 0  # indeks ostatniej filli zaksięgowanej w pamięci

    # -- fakty wejścia / pamięć strat ------------------------------------
    def _current_facts(self, ind_row: dict, bar: dict, target_weight: "float | None") -> dict:
        closes = [float(b["close"]) for b in self.bars[-5:]]
        vol_sma = ind_row.get("vol_sma")
        vr = None
        if vol_sma is not None and math.isfinite(float(vol_sma)) and float(vol_sma) > 0:
            vr = float(bar.get("volume", 0.0)) / float(vol_sma)
        side = 0.0 if target_weight is None else (1.0 if target_weight > 0 else -1.0)
        return entry_facts(closes, ind_row, side, vr)

    def _bookkeep_fill(self, fill, ind_row: dict, bar: dict) -> None:
        """Wejście/dokupienie/zamknięcie/flip → rekord straty do pamięci."""
        entry = self._entry
        if entry is not None and fill.qty * entry["side"] < 0:
            # zamknięcie (lub flip) — realizacja względem vwap wejścia
            closed = min(abs(fill.qty), abs(entry["qty"]))
            pnl = (fill.price - entry["vwap"]) * closed * entry["side"] - fill.fee
            if pnl < -1e-9:
                self.memory.record_loss(
                    entry["facts"], int(bar["ts_ms"]), fill.symbol, pnl,
                    entry.get("reason", "missing"),
                )
            remaining = abs(fill.qty) - closed
            if remaining > 1e-12:  # flip: reszta otwiera przeciwną pozycję
                facts = self._current_facts(ind_row, bar, fill.qty)
                self._entry = {"side": 1.0 if fill.qty > 0 else -1.0,
                               "qty": remaining, "vwap": fill.price,
                               "facts": facts, "reason": "flip po stopie"}
            else:
                self._entry = None
        elif entry is not None and fill.qty * entry["side"] > 0:
            total = abs(entry["qty"]) + abs(fill.qty)
            entry["vwap"] = (entry["vwap"] * abs(entry["qty"])
                             + fill.price * abs(fill.qty)) / total
            entry["qty"] = entry["side"] * total
        else:
            facts = self._current_facts(ind_row, bar, fill.qty)
            self._entry = {"side": 1.0 if fill.qty > 0 else -1.0,
                           "qty": fill.qty, "vwap": fill.price,
                           "facts": facts, "reason": "entry"}

    # -- subskrypcje (dashboard / MCP) ---------------------------------
    def subscribe(self, fn) -> None:
        self._listeners.append(fn)

    def _emit(self, event: dict) -> None:
        for fn in list(self._listeners):
            try:
                fn(event)
            except Exception:  # dashboard nie może wywrócić desku
                pass

    # -- jedna świeca ---------------------------------------------------
    def on_bar(self, bar: "dict | Bar", ind_row: "dict | None" = None) -> dict:
        """Jedna zamknięta świeca. `ind_row` = precomputed wskaźniki (opcjonalnie).

        W trybie live (dashboard/stream) wskaźniki można liczyć przyrostowo;
        w backteście/replay `run()` liczy je JEDNAZ na całej serii — dokładnie
        tak samo, bo są przyczynowe (zależą tylko od przeszłych świec).
        """
        if isinstance(bar, Bar):
            bar = bar.to_dict()
        # MakerBroker (i podobne) wypełniają oczekujące zlecenia cenami TEJ
        # świecy — zanim policzymy pozycję/equity dla bieżącej decyzji.
        hook = getattr(self.broker, "on_bar_close", None)
        if hook is not None:
            hook(bar)
        self.bars.append(bar)
        if ind_row is None:
            df = bars_to_frame(self.bars)
            ind = compute_indicators(df)
            ind_row = {k: last_valid(v) for k, v in ind.items()}
        else:
            ind = ind_row
            df = bars_to_frame(self.bars)  # kontekst strategii (tani; bez wskaźników)
        price = float(bar["close"])
        ts_ms = int(bar["ts_ms"])
        position = self.broker.position(self.config.symbol)
        equity = self.broker.equity({self.config.symbol: price})

        ctx = SignalContext(
            ts_ms=ts_ms,
            symbol=self.config.symbol,
            price=price,
            bars=df,
            ind=ind,
            position=position,
            equity=equity,
            cash=self.broker.cash,
        )
        sig = self.strategy(ctx)
        rd = self.risk.check(sig.target_weight, price, ts_ms, position, equity)

        # Memory gate (@0xGull: "memory can only say no"). Sprawdzamy tylko
        # NOWE wejścia (would_trade); flatten na kill switchu przechodzi
        # zawsze — redukcja ryzyka nie może być blokowana przez pamięć.
        memory_verdict = None
        if self.memory is not None and rd.allowed and rd.would_trade:
            facts_now = self._current_facts(ind_row, bar, sig.target_weight)
            memory_verdict = self.memory.check(facts_now)
            if not memory_verdict.allowed:
                rd = RiskDecision(False, memory_verdict.reason, None)
                self.memory.record_skip(ts_ms, memory_verdict.pattern,
                                        memory_verdict.score, price)

        fill = None
        if rd.allowed and rd.would_trade and rd.clamped_weight is not None:
            target_units = rd.clamped_weight * equity / price
            fill = self.broker.market_order(
                self.config.symbol, target_units, price, ts_ms
            )
        elif not rd.allowed and self.risk.limits.kill_switch and position != 0.0:
            # Kill switch: spłaszczamy pozycję (to REDUKCJA ryzyka, więc dozwolona
            # mimo blokady nowych zleceń — jak realny „flatten" u brokera).
            # MakerBroker: flatten jest natychmiastowy (taker); PaperBroker: market.
            flatten = getattr(self.broker, "flatten", None)
            if flatten is not None:
                fill = flatten(self.config.symbol, price, ts_ms)
            else:
                fill = self.broker.market_order(self.config.symbol, 0.0, price, ts_ms)

        # Księgowanie wejść/wyjść do pamięci strat (patterny tagowane z
        # FAKTÓW WEJŚCIA; realizacja liczona z filli).
        if self.memory is not None:
            for f in self.broker.fills[self._fills_seen:]:
                self._bookkeep_fill(f, ind_row, bar)
            self._fills_seen = len(self.broker.fills)

        equity = self.broker.equity({self.config.symbol: price})
        position = self.broker.position(self.config.symbol)
        decision = {
            "ts_ms": ts_ms,
            "symbol": self.config.symbol,
            "price": price,
            "indicators": {k: last_valid(v) for k, v in ind.items()},            "signal_weight": sig.target_weight,
            "signal_reason": sig.reason,
            "fair_value": sig.fair_value,
            "allowed": bool(rd.allowed),
            "risk_reason": rd.reason,
            "clamped_weight": rd.clamped_weight,
            "memory": (None if memory_verdict is None else
                       {"level": memory_verdict.level, "pattern": memory_verdict.pattern,
                        "score": memory_verdict.score}),
            "fill": fill.to_dict() if fill else None,
            "equity": equity,
            "cash": self.broker.cash,
            "position": position,
            "risk": self.risk.snapshot(equity),
        }
        decision = _sanitize(decision)
        self.decisions.append(decision)
        self.equity_curve.append(
            {
                "ts_ms": ts_ms,
                "equity": equity,
                "cash": self.broker.cash,
                "position": position,
                "price": price,
            }
        )
        if self.store is not None:
            self.store.append(decision)
        self._emit({"type": "decision", "data": decision})
        return decision

    # -- przebieg -------------------------------------------------------
    def run(self, bars: "pl.DataFrame | list[dict]") -> dict:
        if isinstance(bars, pl.DataFrame):
            rows = bars.to_dicts()
        else:
            rows = list(bars)
        inds = compute_indicators(bars_to_frame(rows))
        for i, bar in enumerate(rows):
            row = {k: float(inds[k][i]) for k in inds}
            self.on_bar(bar, ind_row=row)
        return self.summary()

    # -- podsumowanie ---------------------------------------------------
    def summary(self) -> dict:
        eq = [e["equity"] for e in self.equity_curve]
        rets = portfolio.returns_from_equity(eq)
        m = portfolio.metrics(rets, periods_per_year(self.config.timeframe))
        m.update(
            {
                "symbol": self.config.symbol,
                "timeframe": self.config.timeframe,
                "strategy": self.config.strategy,
                "n_bars": len(self.bars),
                "n_decisions": len(self.decisions),
                "n_fills": len(self.broker.fills),
                "starting_cash": self.config.starting_cash,
                "final_equity": eq[-1] if eq else self.config.starting_cash,
                "total_pnl": (eq[-1] - self.config.starting_cash) if eq else 0.0,
                "total_fees": float(sum(f.fee for f in self.broker.fills)),
                "total_slippage": float(
                    sum(abs(f.slippage) for f in self.broker.fills)
                ),
                "kill_switch": self.risk.limits.kill_switch,
                "max_drawdown": portfolio.max_drawdown(eq) if eq else 0.0,
            }
        )
        return m

    # -- snapshot dla dashboardu ---------------------------------------
    def snapshot(self, tail: int = 300) -> dict:
        last_price = self.bars[-1]["close"] if self.bars else 0.0
        eq = [e["equity"] for e in self.equity_curve]
        return _sanitize(
            {
                "config": {
                    "symbol": self.config.symbol,
                    "timeframe": self.config.timeframe,
                    "strategy": self.config.strategy,
                    "strategy_params": self.config.strategy_params,
                    "starting_cash": self.config.starting_cash,
                    "fee_rate": self.config.fee_rate,
                    "slippage": self.config.slippage,
                },
                "bars": self.bars[-tail:],
                "equity_curve": self.equity_curve[-tail:],
                "decisions": self.decisions[-tail:],
                "fills": [f.to_dict() for f in self.broker.fills[-tail:]],
                "risk": self.risk.snapshot(
                    self.broker.equity({self.config.symbol: last_price})
                ),
                "memory": (None if self.memory is None else {
                    "losses": len([r for r in self.memory.records if r.get("type") == "loss"]),
                    "skips": len(self.memory.skips()),
                    "stats": self.memory.stats(),
                }),
                "metrics": self.summary(),
                "last_price": last_price,
            }
        )

    # -- kill switch / limity ------------------------------------------
    def kill(self, reason: str = "ręczny kill switch") -> None:
        self.risk.trip(reason)
        self._emit({"type": "kill", "reason": reason})

    def resume(self) -> None:
        self.risk.resume()

    def set_risk(self, name: str, value) -> dict:
        if not hasattr(self.config.risk, name):
            raise ValueError(
                f"nieznany limit {name!r}; dostępne: {list(asdict(self.config.risk))}"
            )
        old = getattr(self.config.risk, name)
        try:
            cast = type(old) if old is not None else float
            setattr(self.config.risk, name, cast(value))
        except Exception as exc:
            raise ValueError(f"nie udało się ustawić {name}={value!r}: {exc}") from exc
        return {"name": name, "old": old, "new": getattr(self.config.risk, name)}
