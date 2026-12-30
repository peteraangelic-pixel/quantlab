"""Silnik tickowy kanonu grid — fill po bid+ask, zasady twarde ze specu.

Reguły fillów (sekcja 2 specu):
- buy-limit fill <=> ASK <= limit (po cenie limitu, bez poślizgu dodatniego),
- sell-limit fill <=> BID >= limit,
- TP long realizuje się po BID >= tp (po cenie tp), TP short po ASK <= tp,
- basket gross mark-to-market: long po BID, short po ASK,
- zlecenia rynkowe (seed, flatten, basket) po przeciwnej stronie księgi
  + opcjonalny slippage stress,
- margin-gate: nowy fill dozwolony <=> (notional_po_fillu/30) <= 0.5*equity,
  fille zablokowane liczone (margin_block_rate),
- komisja $3.50/side/lot = $0.035/oz/side; spread już w bid/ask,
- ASSERT: pozycja żyjąca po 21:00 UTC => WARN + swap FROZEN.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

OZ_PER_LOT = 100
LEVERAGE = 30
MIN_FREE_MARGIN = 0.5
COMMISSION_PER_OZ_SIDE = 0.035
START_EQUITY = 10_000.0
SWAP_LONG_PIPS = -7.93  # pips/noc (pip=0.1 USD/oz), FROZEN
SWAP_SHORT_PIPS = 2.94
SESSION_START = 7  # UTC
SESSION_END = 21


@dataclass
class VariantCfg:
    name: str
    seed_side: int = 0          # -1 short / 0 brak / +1 long
    seed_oz: int = 10
    n_buy: int = 5
    n_sell: int = 4
    step_atr_mult: float = 2.0
    step_clamp: tuple = (6.0, 16.0)
    ladder_oz: tuple = (10, 12, 14, 17, 20)  # per poziom; stała lista = stała skala
    flat_oz: int = 0            # >0: wszystkie poziomy tym wolumenem
    tp_per_oz: float = 10.6
    basket_tp: float = 420.0    # 0 = brak
    basket_cut: float = -2160.0
    daily_stop: float = 0.0     # <0: twardy dzienny stop (realized+floating)
    max_fills_per_day: int = 6  # 0 = bez limitu
    stop_after_basket: bool = True
    atr_kill_switch: bool = False   # ATR18 > 2x mediana(64) => cancel+blokada nowych
    block_fill_hours: tuple = ()    # np. (12,13,14): nowe fille zablokowane
    step_clamp_active: bool = True


W1 = VariantCfg(name="W1_maya_preset", seed_side=-1)
W2 = VariantCfg(name="W2_nasza_maya", seed_side=0, flat_oz=12, basket_cut=-800.0,
                atr_kill_switch=True, block_fill_hours=(12, 13, 14))
W3 = VariantCfg(name="W3_range_minimal", seed_side=0, n_buy=3, n_sell=3,
                step_atr_mult=1.5, flat_oz=12, basket_tp=0.0, basket_cut=0.0,
                daily_stop=-800.0, max_fills_per_day=0, stop_after_basket=False)

VARIANTS = [W1, W2, W3]


@dataclass
class Pos:
    side: int
    oz: int
    entry: float
    tp: float


@dataclass
class DayResult:
    date: object
    pnl: float = 0.0
    fills: int = 0
    blocked_margin: int = 0
    blocked_window: int = 0
    cut: bool = False
    turnover_oz: float = 0.0
    cost: float = 0.0
    min_equity: float = START_EQUITY


def build_m15(ticks: pd.DataFrame) -> pd.DataFrame:
    """Bary M15 bid z ticków (do ATR18)."""
    b = ticks.set_index("ts")["bid"].resample("15min").agg(["first", "max", "min", "last"])
    b.columns = ["open", "high", "low", "close"]
    return b.dropna()


def atr18_series(m15: pd.DataFrame) -> pd.Series:
    tr = pd.concat([
        m15["high"] - m15["low"],
        (m15["high"] - m15["close"].shift()).abs(),
        (m15["low"] - m15["close"].shift()).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(span=18, adjust=False).mean()


def run_variant(cfg: VariantCfg, ticks: pd.DataFrame,
                slippage_market: float = 0.0,
                commission_mult: float = 1.0) -> dict:
    """ticks: kolumny ts (datetime64 UTC, posortowane), bid, ask — jeden symbol.

    Zwraca dict: days (lista DayResult), equity_daily (Series), metryki agregatowe.
    """
    m15 = build_m15(ticks)
    atr = atr18_series(m15)
    atr_med64 = atr.rolling(64).median()

    tvals = ticks["ts"].to_numpy()
    bids = ticks["bid"].to_numpy()
    asks = ticks["ask"].to_numpy()
    hours = ticks["ts"].dt.hour.to_numpy()
    dates = ticks["ts"].dt.date.to_numpy()
    weekday = ticks["ts"].dt.weekday.to_numpy()

    comm = COMMISSION_PER_OZ_SIDE * commission_mult

    balance = START_EQUITY
    positions: list[Pos] = []
    pendings: list[dict] = []
    days: list[DayResult] = []
    cur: DayResult | None = None
    day_stopped = False
    kill_active = False
    built_today = False
    warned_overnight = False

    m15_idx = m15.index

    def equity(i):
        eq = balance
        for p in positions:
            px = bids[i] if p.side > 0 else asks[i]
            eq += (px - p.entry) * p.oz * p.side
        return eq

    def gross_basket(i):
        g = 0.0
        for p in positions:
            px = bids[i] if p.side > 0 else asks[i]
            g += (px - p.entry) * p.oz * p.side
        return g

    def notional(i):
        return sum(p.oz for p in positions) * bids[i]

    def close_pos(p: Pos, px: float, market: bool):
        nonlocal balance
        if market:
            px = px - p.side * slippage_market
        pnl = (px - p.entry) * p.oz * p.side
        c = comm * p.oz  # strona zamykająca
        balance += pnl - c
        cur.pnl += pnl - c
        cur.cost += c
        cur.turnover_oz += p.oz

    def open_pos(side: int, oz: int, px: float, i, market: bool):
        nonlocal balance
        if market:
            px = px + side * slippage_market
        c = comm * oz
        balance -= c
        cur.pnl -= c
        cur.cost += c
        cur.turnover_oz += oz
        positions.append(Pos(side, oz, px, px + side * cfg.tp_per_oz))
        cur.fills += 1

    def flatten(i, market=True):
        for p in list(positions):
            close_pos(p, bids[i] if p.side > 0 else asks[i], market)
        positions.clear()
        pendings.clear()

    n = len(ticks)
    for i in range(n):
        d = dates[i]
        h = hours[i]
        if cur is None or d != cur.date:
            if cur is not None:
                days.append(cur)
            cur = DayResult(date=d)
            day_stopped = False
            built_today = False
            kill_active = False

        is_weekday = weekday[i] < 5
        in_session = is_weekday and SESSION_START <= h < SESSION_END

        # flatten na 21:00 (pierwszy tick >= 21)
        if positions or pendings:
            if h >= SESSION_END or not is_weekday:
                flatten(i)
                if not warned_overnight and h >= 22:
                    warned_overnight = True

        # budowa siatki: pierwszy tick sesji
        if in_session and not built_today and not day_stopped:
            j = m15_idx.searchsorted(tvals[i]) - 1
            if j >= 18:  # ATR ma minimum historii
                a = float(atr.iloc[j])
                step = cfg.step_atr_mult * a
                if cfg.step_clamp_active:
                    step = min(max(step, cfg.step_clamp[0]), cfg.step_clamp[1])
                open_bid = bids[i]
                open_ask = asks[i]
                if cfg.seed_side != 0:
                    open_pos(cfg.seed_side, cfg.seed_oz,
                             open_ask if cfg.seed_side > 0 else open_bid, i, market=True)
                for k in range(max(cfg.n_buy, cfg.n_sell)):
                    oz = cfg.flat_oz if cfg.flat_oz else cfg.ladder_oz[min(k, len(cfg.ladder_oz) - 1)]
                    if k < cfg.n_buy:
                        pendings.append(dict(side=+1, oz=oz, price=open_bid - (k + 1) * step))
                    if k < cfg.n_sell:
                        pendings.append(dict(side=-1, oz=oz, price=open_ask + (k + 1) * step))
                built_today = True

        if not positions and not pendings:
            eq = equity(i)
            cur.min_equity = min(cur.min_equity, eq)
            continue

        # kill-switch ATR (W2)
        if cfg.atr_kill_switch and pendings:
            j = m15_idx.searchsorted(tvals[i]) - 1
            if j >= 64 and not math.isnan(atr_med64.iloc[j]):
                if atr.iloc[j] > 2.0 * atr_med64.iloc[j]:
                    pendings.clear()
                    kill_active = True

        # fille limitów
        if in_session and not day_stopped:
            fills_capped = cfg.max_fills_per_day and cur.fills >= cfg.max_fills_per_day
            for o in list(pendings):
                if fills_capped:
                    break
                hit = (o["side"] > 0 and asks[i] <= o["price"]) or \
                      (o["side"] < 0 and bids[i] >= o["price"])
                if not hit:
                    continue
                if h in cfg.block_fill_hours:
                    cur.blocked_window += 1
                    continue  # pending czeka
                new_notional = notional(i) + o["oz"] * bids[i]
                if new_notional / LEVERAGE > MIN_FREE_MARGIN * equity(i):
                    cur.blocked_margin += 1
                    pendings.remove(o)  # nie mieści się — nie wróci taniej
                    continue
                pendings.remove(o)
                open_pos(o["side"], o["oz"], o["price"], i, market=False)
                fills_capped = cfg.max_fills_per_day and cur.fills >= cfg.max_fills_per_day

        # TP pozycji (po cenie tp, właściwa strona księgi)
        for p in list(positions):
            px = bids[i] if p.side > 0 else asks[i]
            if (p.side > 0 and px >= p.tp) or (p.side < 0 and px <= p.tp):
                close_pos(p, p.tp, market=False)
                positions.remove(p)

        # basket
        if positions and (cfg.basket_tp or cfg.basket_cut):
            g = gross_basket(i)
            if cfg.basket_tp and g >= cfg.basket_tp:
                flatten(i)
                if cfg.stop_after_basket:
                    day_stopped = True
            elif cfg.basket_cut and g <= cfg.basket_cut:
                flatten(i)
                cur.cut = True
                if cfg.stop_after_basket:
                    day_stopped = True

        # dzienny twardy stop (W3): realized dnia + floating
        if cfg.daily_stop and not day_stopped:
            if cur.pnl + gross_basket(i) <= cfg.daily_stop:
                flatten(i)
                cur.cut = True
                day_stopped = True

        eq = equity(i)
        cur.min_equity = min(cur.min_equity, eq)

    if cur is not None:
        if positions:  # koniec danych z otwartymi pozycjami
            flatten(n - 1)
        days.append(cur)

    return summarize(cfg.name, days, warned_overnight)


def summarize(name: str, days: list[DayResult], warned_overnight: bool) -> dict:
    traded = [d for d in days if d.fills > 0 or abs(d.pnl) > 1e-9]
    pnls = np.array([d.pnl for d in traded]) if traded else np.array([0.0])
    eq = START_EQUITY + np.cumsum(pnls)
    peak = np.maximum.accumulate(np.concatenate([[START_EQUITY], eq]))
    dd = float((eq - peak[1:]).min()) if len(eq) else 0.0
    blocked = sum(d.blocked_margin for d in days)
    fills = sum(d.fills for d in days)
    sharpe = float(pnls.mean() / pnls.std() * math.sqrt(252)) if len(pnls) > 1 and pnls.std() > 0 else float("nan")
    return dict(
        name=name,
        n_days=len(traded),
        net=float(pnls.sum()),
        pnl_per_day=float(pnls.mean()) if len(traded) else 0.0,
        hit_days=float((pnls > 0).mean()) if len(traded) else 0.0,
        max_dd=dd,
        worst_day=float(pnls.min()) if len(traded) else 0.0,
        cuts=sum(d.cut for d in traded),
        fills=fills,
        margin_block_rate=blocked / (blocked + fills) if (blocked + fills) else 0.0,
        blocked_window=sum(d.blocked_window for d in days),
        turnover_oz=float(sum(d.turnover_oz for d in days)),
        total_cost=float(sum(d.cost for d in days)),
        sharpe_daily_ann=sharpe,
        warned_overnight=warned_overnight,
        daily_pnl={str(d.date): round(d.pnl, 2) for d in traded},
    )


# --- benchmarki ---

def run_benchmark(kind: str, ticks: pd.DataFrame) -> dict:
    """AL/AS-intraday (60 oz open->close sesji), AL-swap (buy&hold), FLAT."""
    oz = 60
    days = []
    warned = False
    if kind == "FLAT":
        return dict(name="FLAT", net=0.0, n_days=0, daily_pnl={})
    g = ticks.set_index("ts")
    if kind == "AL_swap":
        first, last = g.iloc[0], g.iloc[-1]
        pnl = (last["bid"] - first["ask"]) * oz - 2 * COMMISSION_PER_OZ_SIDE * oz
        nights = pd.date_range(g.index[0].normalize(), g.index[-1].normalize(), freq="D")
        swap = 0.0
        for nt in nights[:-1]:
            mult = 3 if nt.weekday() == 2 else 1
            swap += SWAP_LONG_PIPS * 0.1 * oz * mult
        return dict(name="AL_swap", net=float(pnl + swap), swap=float(swap),
                    n_days=len(nights) - 1, daily_pnl={})
    for d, day in g.groupby(g.index.date):
        if day.index[0].weekday() >= 5:
            continue
        sess = day[(day.index.hour >= SESSION_START) & (day.index.hour < SESSION_END)]
        if len(sess) < 2:
            continue
        if kind == "AL_intraday":
            pnl = (sess["bid"].iloc[-1] - sess["ask"].iloc[0]) * oz
        else:  # AS_intraday
            pnl = (sess["bid"].iloc[0] - sess["ask"].iloc[-1]) * oz
        pnl -= 2 * COMMISSION_PER_OZ_SIDE * oz
        days.append(DayResult(date=d, pnl=float(pnl), fills=1, turnover_oz=2 * oz,
                              cost=2 * COMMISSION_PER_OZ_SIDE * oz))
    return summarize(kind, days, warned)


# --- kontrola GBM ---

def gbm_ticks_like(ticks: pd.DataFrame, seed: int) -> pd.DataFrame:
    """Syntetyczne ticki GBM vol-matched dzień-po-dniu do realnych.

    Sigma z realnych ticków dnia, krok = realne odstępy ticków (ta sama oś czasu),
    spread = realny spread tick-po-ticku (zachowuje koszty mikrostruktury).
    """
    rng = np.random.default_rng(seed)
    out_bid = np.empty(len(ticks))
    spread = (ticks["ask"] - ticks["bid"]).to_numpy()
    bids = ticks["bid"].to_numpy()
    dates = ticks["ts"].dt.date.to_numpy()
    i0 = 0
    for d in pd.unique(dates):
        mask = dates == d
        idx = np.where(mask)[0]
        seg = bids[idx]
        if len(seg) < 3:
            out_bid[idx] = seg
            continue
        lr = np.diff(np.log(seg))
        sigma = lr.std()
        steps = rng.standard_normal(len(seg) - 1) * sigma
        path = np.concatenate([[seg[0]], seg[0] * np.exp(np.cumsum(steps))])
        out_bid[idx] = path
        i0 = idx[-1]
    synth = ticks.copy()
    synth["bid"] = out_bid
    synth["ask"] = out_bid + spread
    return synth
