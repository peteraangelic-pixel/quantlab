"""Replika silnika cBotów grid (Maya_Gold_Grid_ATR / Inca_Gold_Smart_Grid) na barach M1.

Zrekonstruowane z logów/eventów backtestów cTradera (folder cboty/):
- siatka limitów wokół kotwicy, TP per pozycja w pipsach (pip XAUUSD = 0.1 USD),
- basket TP/cut w dolarach (progi STAŁE, wyliczone od salda startowego),
- wolumeny poziomów skalowane bieżącym saldem (0.1 lota na 10k) * 1.2^k,
- seed 0.1 lota o 07:00 UTC; Maya: kierunek = znak ruchu ostatnich 60 min,
  Inca: znak (close - EMA60 na M15) z pasmem neutralnym,
- spacing: Maya = ATR(18, EMA z TR na M15) * mult; Inca = 120 pipsów fixed,
- sesja 07-21 UTC, flatten na koniec; cap dziennych transakcji (Inca 5).

Symulacja: bary M1 bid; ask = bid + spread. Ścieżka wewnątrz bara:
O -> bliższy ekstrem -> dalszy ekstrem -> C (4 ticki, jak cTrader m1 bars).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

PIP = 0.1  # XAUUSD w cTraderze: 1 pip = 0.1 USD
OZ_PER_LOT = 100
LEVERAGE = 30


@dataclass
class BotConfig:
    name: str
    # seed
    seed_mode: str  # "momentum60" | "sell_only" | "buy_only" | "ema_trend"
    seed_lots: float = 0.1
    # spacing
    spacing_mode: str = "atr"  # "atr" | "fixed"
    atr_period: int = 18
    atr_mult: float = 3.4
    fixed_step_pips: float = 120.0
    # grid
    tp_pips: float = 58.0
    sl_pips: float = 0.0  # 0 = brak SL per pozycja
    levels_per_side: int = 6
    grid_style: str = "both"  # "both" (Maya) | "trend" (Inca, jedna strona)
    size_mult: float = 1.2
    base_lots_per_10k: float = 0.1
    max_total_lots_per_10k: float = 1.4
    max_total_lots_hard: float = 14.0
    # basket (progi stałe w $, ustalane od salda startowego: per 10k)
    basket_tp_per_10k: float = 380.0
    basket_cut_per_10k: float = 2280.0
    # sesja
    start_hour: int = 7
    end_hour: int = 21
    # Inca
    ema_period: int = 60
    neutral_band_pips: float = 0.0
    max_trades_per_day: int = 0  # 0 = bez limitu
    daily_loss_stop_pct: float = 0.0
    floating_dd_stop_pct: float = 0.0
    # koszty
    spread_usd: float = 0.4  # 4 pipsy
    commission_per_lot_side: float = 3.5
    swap_long_per_lot: float = -7.57
    swap_short_per_lot: float = 2.76
    # "optimistic": fill/TP na cenie biezacego ticku (artefakt backtestu cTradera
    # na barach M1: dodatni poslizg na lukach i ekstremach barow).
    # "realistic": limit na cenie limitu, TP na cenie TP (bez darmowego poslizgu).
    # "strict": jak realistic + basket/stopy oceniane i egzekwowane tylko na
    # zamknieciu bara M1 (bez flattenu na ekstremach barow).
    fill_mode: str = "optimistic"


MAYA_LOW = BotConfig(
    name="maya_low", seed_mode="momentum60", spacing_mode="atr", atr_mult=3.4,
    tp_pips=58.0, basket_tp_per_10k=380.0, basket_cut_per_10k=2280.0,
    max_total_lots_per_10k=1.1,
)

MAYA_HIGH = BotConfig(
    name="maya_high", seed_mode="sell_only", spacing_mode="atr", atr_mult=1.8,
    tp_pips=106.0, basket_tp_per_10k=420.0, basket_cut_per_10k=2160.0,
    max_total_lots_per_10k=1.4,
)

INCA = BotConfig(
    name="inca", seed_mode="ema_trend", spacing_mode="fixed", fixed_step_pips=120.0,
    tp_pips=290.0, sl_pips=5000.0, grid_style="trend",
    basket_tp_per_10k=950.0, basket_cut_per_10k=2850.0,
    max_trades_per_day=5, daily_loss_stop_pct=25.0, floating_dd_stop_pct=25.0,
    neutral_band_pips=0.0,
)


@dataclass
class Position:
    side: int  # +1 long, -1 short
    units: int  # oz (1 = 0.01 lota)
    entry: float  # cena wykonania (ask dla long, bid dla short)
    tp: float
    sl: float | None
    open_ts: pd.Timestamp


@dataclass
class Pending:
    side: int
    units: int
    price: float  # limit: long fill gdy ask <= price; short gdy bid >= price
    tp_pips: float


@dataclass
class Result:
    trades: list = field(default_factory=list)
    balance_curve: list = field(default_factory=list)
    events: list = field(default_factory=list)


class GridBot:
    def __init__(self, cfg: BotConfig, start_balance: float = 10_000.0):
        self.cfg = cfg
        self.balance = start_balance
        self.basket_tp = cfg.basket_tp_per_10k * start_balance / 10_000.0
        self.basket_cut = cfg.basket_cut_per_10k * start_balance / 10_000.0
        self.positions: list[Position] = []
        self.pendings: list[Pending] = []
        self.res = Result()
        self.day_stopped = False
        self.trades_today = 0
        self.day_start_balance = start_balance
        self.min_equity_today = start_balance
        self.max_equity = start_balance
        self.min_equity = start_balance

    # --- pomocnicze ---
    def units_base(self) -> int:
        return max(1, round(self.cfg.base_lots_per_10k * OZ_PER_LOT * self.balance / 10_000.0))

    def ladder_units(self, k: int) -> int:
        u = float(self.units_base())
        for _ in range(k):
            u = round(u * self.cfg.size_mult)
        return int(u)

    def commission(self, units: int) -> float:
        return self.cfg.commission_per_lot_side * units / OZ_PER_LOT

    def gross_basket(self, bid: float) -> float:
        ask = bid + self.cfg.spread_usd
        tot = 0.0
        for p in self.positions:
            px = bid if p.side > 0 else ask
            tot += (px - p.entry) * p.units * p.side
        return tot

    def equity(self, bid: float) -> float:
        return self.balance + self.gross_basket(bid)

    # --- cykl życia ---
    def close_position(self, p: Position, price: float, ts, reason: str):
        pnl = (price - p.entry) * p.units * p.side
        comm = self.commission(p.units) * 2
        self.balance += pnl - comm
        self.res.trades.append(dict(
            open_ts=p.open_ts, close_ts=ts, side=p.side, units=p.units,
            entry=p.entry, exit=price, pnl=pnl, comm=comm, reason=reason,
        ))

    def flatten(self, bid: float, ts, reason: str):
        ask = bid + self.cfg.spread_usd
        for p in list(self.positions):
            self.close_position(p, bid if p.side > 0 else ask, ts, reason)
        self.positions.clear()
        self.pendings.clear()

    def open_position(self, side: int, units: int, fill_price: float, tp_pips: float, ts):
        tp = fill_price + side * tp_pips * PIP
        sl = None
        if self.cfg.sl_pips > 0:
            sl = fill_price - side * self.cfg.sl_pips * PIP
        self.positions.append(Position(side, units, fill_price, tp, sl, ts))
        self.trades_today += 1

    def build_grid(self, anchor: float, step: float, bid: float, seed_side: int, ts):
        cfg = self.cfg
        cap = min(cfg.max_total_lots_per_10k * self.balance / 10_000.0,
                  cfg.max_total_lots_hard) * OZ_PER_LOT
        committed = sum(p.units for p in self.positions)
        ask = bid + cfg.spread_usd
        if cfg.grid_style == "trend":
            # Inca: 6 limitów po stronie trendu od kotwicy (EMA60)
            for k in range(cfg.levels_per_side):
                units = self.ladder_units(k)
                price = anchor - seed_side * step * (k + 1)
                if committed + units > cap:
                    break
                self.pendings.append(Pending(seed_side, units, price, cfg.tp_pips))
                committed += units
        else:
            # Maya: naprzemiennie Buy L1, Sell L1, Buy L2 ... wokół kotwicy
            for k in range(cfg.levels_per_side):
                units = self.ladder_units(k)
                for side in (+1, -1):
                    price = anchor - side * step * (k + 1)
                    # SkipPassedLevels: poziom po złej stronie rynku pomijamy
                    if side > 0 and price >= ask:
                        continue
                    if side < 0 and price <= bid:
                        continue
                    if committed + units > cap:
                        return
                    self.pendings.append(Pending(side, units, price, cfg.tp_pips))
                    committed += units

    # --- obsługa ticku ---
    def on_tick(self, bid: float, ts, is_close_tick: bool = True):
        cfg = self.cfg
        ask = bid + cfg.spread_usd
        eq = self.equity(bid)
        self.min_equity = min(self.min_equity, eq)
        self.max_equity = max(self.max_equity, eq)
        self.min_equity_today = min(self.min_equity_today, eq)

        # fills limitów
        if not self.day_stopped:
            for o in list(self.pendings):
                if cfg.max_trades_per_day and self.trades_today >= cfg.max_trades_per_day:
                    break
                filled = (o.side > 0 and ask <= o.price) or (o.side < 0 and bid >= o.price)
                if filled:
                    if cfg.fill_mode == "optimistic":
                        fill = ask if o.side > 0 else bid
                    else:
                        fill = o.price
                    self.pendings.remove(o)
                    self.open_position(o.side, o.units, fill, o.tp_pips, ts)
                    if cfg.max_trades_per_day and self.trades_today >= cfg.max_trades_per_day:
                        self.pendings.clear()
                        self.res.events.append((ts, "daily_cap"))

        # TP / SL pozycji
        for p in list(self.positions):
            px = bid if p.side > 0 else ask
            if (p.side > 0 and px >= p.tp) or (p.side < 0 and px <= p.tp):
                exit_px = px if cfg.fill_mode == "optimistic" else p.tp
                self.close_position(p, exit_px, ts, "tp")
                self.positions.remove(p)
            elif p.sl is not None and ((p.side > 0 and px <= p.sl) or (p.side < 0 and px >= p.sl)):
                exit_px = px if cfg.fill_mode == "optimistic" else p.sl
                self.close_position(p, exit_px, ts, "sl")
                self.positions.remove(p)

        # basket (w trybie strict: tylko na zamknieciu bara)
        if cfg.fill_mode == "strict" and not is_close_tick:
            return
        if self.positions:
            g = self.gross_basket(bid)
            if g >= self.basket_tp:
                self.flatten(bid, ts, "basket_tp")
                self.day_stopped = True
                self.res.events.append((ts, "basket_tp"))
            elif g <= -self.basket_cut:
                self.flatten(bid, ts, "basket_cut")
                self.day_stopped = True
                self.res.events.append((ts, "basket_cut"))

        # dzienne stopy (Inca)
        if cfg.daily_loss_stop_pct and not self.day_stopped:
            if self.equity(bid) - self.day_start_balance <= -cfg.daily_loss_stop_pct / 100 * self.day_start_balance:
                self.flatten(bid, ts, "daily_loss_stop")
                self.day_stopped = True
                self.res.events.append((ts, "daily_loss_stop"))
        if cfg.floating_dd_stop_pct and not self.day_stopped and self.positions:
            if self.gross_basket(bid) <= -cfg.floating_dd_stop_pct / 100 * self.balance:
                self.flatten(bid, ts, "floating_dd_stop")
                self.day_stopped = True
                self.res.events.append((ts, "floating_dd_stop"))


def ticks_from_bar(o, h, l, c):
    if abs(h - o) <= abs(o - l):
        return (o, h, l, c)
    return (o, l, h, c)


def run_bot(cfg: BotConfig, m1: pd.DataFrame, start_balance: float = 10_000.0,
            spread_override: float | None = None) -> Result:
    """m1: DataFrame index=ts(UTC) kolumny open/high/low/close (bid)."""
    if spread_override is not None:
        cfg = BotConfig(**{**cfg.__dict__, "spread_usd": spread_override})
    bot = GridBot(cfg, start_balance)

    # wskaźniki na M15
    m15 = m1[["open", "high", "low", "close"]].resample("15min").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
    tr = pd.concat([
        m15["high"] - m15["low"],
        (m15["high"] - m15["close"].shift()).abs(),
        (m15["low"] - m15["close"].shift()).abs(),
    ], axis=1).max(axis=1)
    atr = tr.ewm(span=cfg.atr_period, adjust=False).mean()
    ema = m15["close"].ewm(span=cfg.ema_period, adjust=False).mean()
    # zamknięcia M1 do reguły momentum (ostatnie 60 min)
    m1c = m1["close"]

    cur_day = None
    seeded_today = False
    idx_m15 = m15.index

    arr = m1[["open", "high", "low", "close"]].to_numpy()
    times = m1.index

    for i in range(len(m1)):
        ts = times[i]
        o, h, l, c = arr[i]
        day = ts.date()
        hh = ts.hour

        if day != cur_day:
            cur_day = day
            seeded_today = False
            bot.day_stopped = False
            bot.trades_today = 0
            bot.day_start_balance = bot.balance
            bot.min_equity_today = bot.balance

        in_session = cfg.start_hour <= hh < cfg.end_hour and ts.weekday() < 5

        # seed o 07:00 (pierwszy bar sesji)
        if in_session and not seeded_today and not bot.day_stopped and not bot.positions:
            side = None
            j = idx_m15.searchsorted(ts) - 1
            if cfg.seed_mode == "sell_only":
                side = -1
            elif cfg.seed_mode == "buy_only":
                side = +1
            elif cfg.seed_mode == "momentum60":
                if i >= 60:
                    d = m1c.iloc[i - 1] - m1c.iloc[i - 61]
                    side = +1 if d > 0 else -1
            elif cfg.seed_mode == "ema_trend":
                if j >= cfg.ema_period:
                    d = m15["close"].iloc[j] - ema.iloc[j]
                    if abs(d) > cfg.neutral_band_pips * PIP:
                        side = +1 if d > 0 else -1
            if side is not None:
                bid0 = o
                ask0 = bid0 + cfg.spread_usd
                entry = ask0 if side > 0 else bid0
                units = round(cfg.seed_lots * OZ_PER_LOT)
                bot.open_position(side, units, entry, cfg.tp_pips, ts)
                # spacing
                if cfg.spacing_mode == "atr":
                    step = cfg.atr_mult * atr.iloc[j]
                    anchor = entry
                else:
                    step = cfg.fixed_step_pips * PIP
                    anchor = ema.iloc[j]
                bot.build_grid(anchor, step, bid0, side, ts)
                seeded_today = True

        # 4 ticki z bara
        path = ticks_from_bar(o, h, l, c)
        for n, px in enumerate(path):
            bot.on_tick(px, ts, is_close_tick=(n == len(path) - 1))

        # koniec sesji: flatten
        if hh >= cfg.end_hour or ts.weekday() >= 5:
            if bot.positions or bot.pendings:
                bot.flatten(c, ts, "eod")

        # swap o 21:00 (x3 w środę)
        if hh == 21 and ts.minute == 0 and bot.positions:
            mult3 = 3 if ts.weekday() == 2 else 1
            for p in bot.positions:
                rate = cfg.swap_long_per_lot if p.side > 0 else cfg.swap_short_per_lot
                bot.balance += rate * p.units / OZ_PER_LOT * mult3

        if i % 1440 == 0 or i == len(m1) - 1:
            bot.res.balance_curve.append((ts, bot.balance, bot.equity(c)))

    bot.res.final_balance = bot.balance
    bot.res.min_equity = bot.min_equity
    bot.res.max_equity = bot.max_equity
    return bot.res
