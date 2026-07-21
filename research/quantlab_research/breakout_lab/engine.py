"""Silnik strategii dwukierunkowej (breakout momentum + opcjonalny scalping)
na uczciwych tikach bid+ask. Rdzeń egzekucji przejęty z grid_canon:

Reguły fillów (te same twarde zasady co kanon grid — inaczej porownanie
byloby nieuczciwe):
- wejscie market long po ASK, short po BID (koszt spreadu placony od razu),
- stop-loss long: gdy BID <= SL -> wyjscie po SL minus slippage (stop realny
  egzekwuje sie po gorszej cenie), short symetrycznie po ASK,
- take-profit long po BID >= TP (po cenie TP), short po ASK <= TP,
- trailing/breakeven ruszaja SL wylacznie w strone zysku,
- sizing frakcja-ryzyka: oz = risk_frac*equity / dystans_SL (w cenie),
- margin-gate 1:30 / MinFreeMargin 50% (ten sam co kanon),
- komisja $0.035/oz/side; spread juz w bid/ask,
- flat-overnight (opcja): zamkniecie wszystkiego na koniec sesji (bez swapa),
- sesja 07-21 UTC (opcja session_only).

Filozofia: budujemy przejrzysta (NIE zaszyfrowana) mechanike, ktora ma
jedyna wlasciwosc jaka przezyla uczciwe testy w tym projekcie: wejscie na
wybiciu (kierunek) + wyjscie trailingiem (obcinanie strat, jazda z trendem).
Dwukierunkowa, wiec ma zarabiac i na wzrostach, i na spadkach.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

OZ_PER_LOT = 100
LEVERAGE = 30
MIN_FREE_MARGIN = 0.5
COMMISSION_PER_OZ_SIDE = 0.035
START_EQUITY = 10_000.0
SESSION_START = 7   # UTC
SESSION_END = 21
# swap (financing) w pipach/noc, pip=0.1 USD/oz — z kanonu grid (FROZEN).
# Long placi, short dostaje drobne. Liczy sie TYLKO gdy flat_overnight=False.
SWAP_LONG_PIPS = -7.93
SWAP_SHORT_PIPS = 2.94

# mapowanie nazwy timeframe -> regula resample pandas
TF_RULE = {
    "m1": "1min", "m5": "5min", "m15": "15min",
    "h1": "1h", "h2": "2h", "h4": "4h",
}


@dataclass
class StratCfg:
    name: str
    tf: str = "h1"                 # timeframe sygnalu (klucz TF_RULE)
    # --- wejscie: wybicie kanalu Donchiana ---
    donchian_n: int = 20           # ile barow wstecz na kanal high/low
    atr_n: int = 14                # okres ATR (bary)
    entry_buffer_atr: float = 0.0  # wybicie musi przekroczyc kanal o tyle ATR
    both_sides: bool = True        # long+short (False = tylko long)
    # --- wyjscie ---
    sl_atr: float = 2.0            # poczatkowy SL = sl_atr * ATR(entry)
    trail_atr: float = 2.5         # dystans trailingu = trail_atr * ATR(entry)
    be_trigger_atr: float = 1.0    # po zysku >= be_trigger_atr*ATR -> SL na BE+lock
    be_lock_atr: float = 0.1       # zamek BE = be_lock_atr*ATR ponad wejscie
    tp_atr: float = 0.0            # 0 = brak twardego TP (czysty trailing)
    # --- tryb ABSOLUTNY (architektura wyjsc jak Smart_Trade P_D: szeroki stop,
    #     ciasny trailing, BE w USD/oz). Gdy sl_abs>0 nadpisuje mnozniki ATR. ---
    sl_abs: float = 0.0                # np. 292.35 (StopLossPips 2923.5, pip=0.1)
    trail_abs: float = 0.0             # np. 3.1 (TrailingSL 31)
    be_trig_abs_long: float = 0.0      # np. 49.7 (BuyBreakeven 497)
    be_trig_abs_short: float = 0.0     # np. 39.9 (SellBreakeven 399)
    be_lock_abs: float = 0.0
    trail_only_after_be: bool = False  # trailing rusza dopiero po progu BE
                                       # (tak dziala Smart_Trade P_D)
    # --- sizing / ryzyko ---
    risk_frac: float = 0.01        # frakcja equity ryzykowana na trade (dyst. SL)
    max_positions: int = 1         # ile jednoczesnych pozycji
    max_oz: int = 300              # twardy cap wolumenu (oz)
    # --- filtry ---
    session_only: bool = True
    flat_overnight: bool = True
    cooldown_bars: int = 1         # ile barow przerwy po zamknieciu przed nowym wejsciem
    slippage_stop: float = 0.0     # dodatkowy poslizg na stopie (USD/oz)
    # --- scalp (mean-reversion) tryb dodatkowy ---
    scalp: bool = False            # wlaczyc fade-scalp w rezimie zakresu
    scalp_ext_atr: float = 1.5     # ile ATR ponad EMA(scalp_ema) zeby fadowac
    scalp_ema: int = 20
    scalp_tp_atr: float = 0.6
    scalp_sl_atr: float = 1.0
    scalp_adx_max: float = 20.0    # scalp tylko gdy ADX < to (rynek w zakresie)
    scalp_risk_frac: float = 0.005


@dataclass
class Trade:
    side: int
    oz: int
    entry: float
    sl: float
    tp: float
    atr: float
    bar_open_idx: int
    kind: str          # "breakout" | "scalp"
    peak: float        # najlepsza cena od wejscia (do trailingu)
    be_done: bool = False
    # dystanse zamrozone w chwili wejscia (USD/oz) — pozwalaja mieszac
    # tryb ATR i tryb absolutny bez rozgalezien w petli
    trail_d: float = 0.0
    be_trig: float = 0.0
    be_lock: float = 0.0


@dataclass
class TradeRec:
    date: object
    side: int
    kind: str
    oz: int
    entry: float
    exit: float
    pnl: float
    reason: str        # sl | tp | trail | eod | be


# ------------------------- bary i wskazniki -------------------------

def build_bars(ticks: pd.DataFrame, tf: str) -> pd.DataFrame:
    rule = TF_RULE[tf]
    b = ticks.set_index("ts")["bid"].resample(rule).agg(["first", "max", "min", "last"])
    b.columns = ["open", "high", "low", "close"]
    return b.dropna()


def atr_series(bars: pd.DataFrame, n: int) -> pd.Series:
    tr = pd.concat([
        bars["high"] - bars["low"],
        (bars["high"] - bars["close"].shift()).abs(),
        (bars["low"] - bars["close"].shift()).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / n, adjust=False).mean()


def adx_series(bars: pd.DataFrame, n: int = 14) -> pd.Series:
    up = bars["high"].diff()
    dn = -bars["low"].diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = pd.concat([
        bars["high"] - bars["low"],
        (bars["high"] - bars["close"].shift()).abs(),
        (bars["low"] - bars["close"].shift()).abs(),
    ], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1.0 / n, adjust=False).mean()
    pdi = 100 * pd.Series(plus_dm, index=bars.index).ewm(alpha=1.0 / n, adjust=False).mean() / atr
    mdi = 100 * pd.Series(minus_dm, index=bars.index).ewm(alpha=1.0 / n, adjust=False).mean() / atr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=1.0 / n, adjust=False).mean()


# ------------------------- glowny silnik -------------------------

def run_strategy(cfg: StratCfg, ticks: pd.DataFrame) -> dict:
    """ticks: kolumny ts (datetime64 UTC posortowane), bid, ask (jeden symbol)."""
    bars = build_bars(ticks, cfg.tf)
    if len(bars) < max(cfg.donchian_n, cfg.atr_n) + 5:
        return _summarize(cfg.name, cfg.tf, [], START_EQUITY, [])
    atr = atr_series(bars, cfg.atr_n).to_numpy()
    hi = bars["high"].rolling(cfg.donchian_n).max().shift(1).to_numpy()
    lo = bars["low"].rolling(cfg.donchian_n).min().shift(1).to_numpy()
    bclose = bars["close"].to_numpy()
    ema = bars["close"].ewm(span=cfg.scalp_ema, adjust=False).mean().to_numpy() if cfg.scalp else None
    adx = adx_series(bars).to_numpy() if cfg.scalp else None
    # WAZNE: index resample = lewa krawedz bara (czas otwarcia). Bar jest
    # ZAMKNIETY i dostepny dopiero po swojej prawej krawedzi = open + tf.
    # Uzycie lewej krawedzi = look-ahead (widzimy przyszle OHLC). Dlatego
    # "ostatni zamkniety bar" liczymy po czasie ZAMKNIECIA.
    tf_delta = pd.Timedelta(TF_RULE[cfg.tf])
    bar_close_ts = (bars.index + tf_delta).to_numpy()

    tvals = ticks["ts"].to_numpy()
    bids = ticks["bid"].to_numpy()
    asks = ticks["ask"].to_numpy()
    hours = ticks["ts"].dt.hour.to_numpy()
    dates = ticks["ts"].dt.date.to_numpy()
    weekday = ticks["ts"].dt.weekday.to_numpy()

    balance = START_EQUITY
    open_trades: list[Trade] = []
    recs: list[TradeRec] = []
    equity_curve: list[tuple] = []
    last_bar_seen = -1
    cooldown_until_bar = -1
    cur_date = None
    min_equity_day = START_EQUITY
    day_min_records: list[float] = []

    def cur_equity(i):
        eq = balance
        for t in open_trades:
            px = bids[i] if t.side > 0 else asks[i]
            eq += (px - t.entry) * t.oz * t.side
        return eq

    def notional():
        return sum(t.oz for t in open_trades)

    def close_trade(t: Trade, px: float, i, reason: str, market_slip: float = 0.0):
        nonlocal balance
        px_eff = px - t.side * market_slip
        pnl = (px_eff - t.entry) * t.oz * t.side
        comm = COMMISSION_PER_OZ_SIDE * t.oz
        balance += pnl - comm
        recs.append(TradeRec(dates[i], t.side, t.kind, t.oz, t.entry, px_eff,
                             pnl - comm, reason))

    def try_open(side, i, price_ref, atr_v, sl_dist, tp_dist, kind, risk_frac):
        nonlocal balance
        if sl_dist <= 0:
            return
        risk_dollars = risk_frac * cur_equity(i)
        oz = int(risk_dollars / sl_dist)
        if oz < 1:
            oz = 1
        oz = min(oz, cfg.max_oz)
        # margin-gate: (notional_po + oz)/30 <= 0.5*equity
        entry_px = asks[i] if side > 0 else bids[i]
        new_notional = (notional() + oz) * entry_px
        if new_notional / LEVERAGE > MIN_FREE_MARGIN * cur_equity(i):
            oz = int(MIN_FREE_MARGIN * cur_equity(i) * LEVERAGE / entry_px) - notional()
            if oz < 1:
                return
        comm = COMMISSION_PER_OZ_SIDE * oz
        balance -= comm
        recs.append(TradeRec(dates[i], side, kind, oz, entry_px, entry_px, -comm, "open"))
        sl = entry_px - side * sl_dist
        tp = entry_px + side * tp_dist if tp_dist > 0 else 0.0
        # dystanse wyjscia: tryb absolutny (jesli ustawiony) albo mnozniki ATR
        trail_d = cfg.trail_abs if cfg.trail_abs > 0 else cfg.trail_atr * atr_v
        if cfg.sl_abs > 0 or cfg.be_trig_abs_long > 0:
            be_trig = cfg.be_trig_abs_long if side > 0 else cfg.be_trig_abs_short
            be_lock = cfg.be_lock_abs
        else:
            be_trig = cfg.be_trigger_atr * atr_v
            be_lock = cfg.be_lock_atr * atr_v
        open_trades.append(Trade(side, oz, entry_px, sl, tp, atr_v,
                                 bar_open_idx=last_bar_seen, kind=kind, peak=entry_px,
                                 trail_d=trail_d, be_trig=be_trig, be_lock=be_lock))

    n = len(ticks)
    for i in range(n):
        d = dates[i]
        h = hours[i]
        wd = weekday[i]
        if cur_date is None:
            cur_date = d
        if d != cur_date:
            # swap za przetrzymanie przez granice doby (tylko gdy cos otwarte —
            # przy flat_overnight nic nie zyje o polnocy, wiec 0)
            if open_trades:
                mult = 3 if cur_date.weekday() == 2 else 1  # potrojny ze srody
                for t in open_trades:
                    sw = (SWAP_LONG_PIPS if t.side > 0 else SWAP_SHORT_PIPS) * 0.1 * t.oz * mult
                    balance += sw
                    recs.append(TradeRec(cur_date, t.side, "swap", t.oz,
                                         t.entry, t.entry, sw, "swap"))
            day_min_records.append(min_equity_day)
            cur_date = d
            min_equity_day = balance

        is_weekday = wd < 5
        in_session = (not cfg.session_only) or (is_weekday and SESSION_START <= h < SESSION_END)

        # flat overnight / weekend
        if open_trades and cfg.flat_overnight:
            if (cfg.session_only and (h >= SESSION_END or not is_weekday)) or not is_weekday:
                for t in list(open_trades):
                    close_trade(t, bids[i] if t.side > 0 else asks[i], i, "eod")
                open_trades.clear()

        # nowy zamkniety bar? (bar dostepny dopiero po czasie zamkniecia)
        bar_idx = np.searchsorted(bar_close_ts, tvals[i], side="right") - 1

        # --- zarzadzanie otwartymi pozycjami (per tick) ---
        for t in list(open_trades):
            px_fav = bids[i] if t.side > 0 else asks[i]   # mark long po bid
            # aktualizacja peak + trailing
            if t.side > 0:
                if px_fav > t.peak:
                    t.peak = px_fav
                # breakeven
                if not t.be_done and (t.peak - t.entry) >= t.be_trig:
                    t.sl = max(t.sl, t.entry + t.be_lock)
                    t.be_done = True
                # trailing (opcjonalnie dopiero po progu BE — tak jak P_D)
                if t.be_done or not cfg.trail_only_after_be:
                    trail = t.peak - t.trail_d
                    if trail > t.sl:
                        t.sl = trail
            else:
                if px_fav < t.peak:
                    t.peak = px_fav
                if not t.be_done and (t.entry - t.peak) >= t.be_trig:
                    t.sl = min(t.sl, t.entry - t.be_lock)
                    t.be_done = True
                if t.be_done or not cfg.trail_only_after_be:
                    trail = t.peak + t.trail_d
                    if trail < t.sl:
                        t.sl = trail
            # TP (po cenie TP)
            if t.tp > 0:
                if (t.side > 0 and bids[i] >= t.tp) or (t.side < 0 and asks[i] <= t.tp):
                    close_trade(t, t.tp, i, "tp")
                    open_trades.remove(t)
                    cooldown_until_bar = bar_idx + cfg.cooldown_bars
                    continue
            # SL (stop egzekwuje sie realnie po gorszej -> slippage)
            hit_sl = (t.side > 0 and bids[i] <= t.sl) or (t.side < 0 and asks[i] >= t.sl)
            if hit_sl:
                # w zysku (SL na/za wejsciem) = trail; ponizej wejscia = realna strata
                reason = "trail" if t.side * (t.sl - t.entry) >= 0 else "sl"
                close_trade(t, t.sl, i, reason, market_slip=cfg.slippage_stop)
                open_trades.remove(t)
                cooldown_until_bar = bar_idx + cfg.cooldown_bars

        # --- sygnaly na zamknieciu nowego bara ---
        if bar_idx > last_bar_seen and bar_idx >= 1:
            last_bar_seen = bar_idx
            j = bar_idx  # ostatni ZAMKNIETY bar
            a = atr[j]
            can_enter = (in_session and len(open_trades) < cfg.max_positions
                         and bar_idx >= cooldown_until_bar
                         and not (np.isnan(a) or a <= 0))
            if can_enter and not (cfg.flat_overnight and cfg.session_only and h >= SESSION_END):
                buf = cfg.entry_buffer_atr * a
                long_sig = (not np.isnan(hi[j])) and bclose[j] > hi[j] + buf
                short_sig = cfg.both_sides and (not np.isnan(lo[j])) and bclose[j] < lo[j] - buf
                did = False
                sl_d = cfg.sl_abs if cfg.sl_abs > 0 else cfg.sl_atr * a
                if long_sig:
                    try_open(+1, i, asks[i], a, sl_d,
                             cfg.tp_atr * a, "breakout", cfg.risk_frac)
                    did = True
                elif short_sig:
                    try_open(-1, i, bids[i], a, sl_d,
                             cfg.tp_atr * a, "breakout", cfg.risk_frac)
                    did = True
                # scalp fade w rezimie zakresu (jesli brak wybicia)
                if cfg.scalp and not did and len(open_trades) < cfg.max_positions:
                    if not np.isnan(adx[j]) and adx[j] < cfg.scalp_adx_max:
                        ext = (bclose[j] - ema[j])
                        if ext > cfg.scalp_ext_atr * a:      # rozciagniecie w gore -> short
                            try_open(-1, i, bids[i], a, cfg.scalp_sl_atr * a,
                                     cfg.scalp_tp_atr * a, "scalp", cfg.scalp_risk_frac)
                        elif -ext > cfg.scalp_ext_atr * a:   # w dol -> long
                            try_open(+1, i, asks[i], a, cfg.scalp_sl_atr * a,
                                     cfg.scalp_tp_atr * a, "scalp", cfg.scalp_risk_frac)

        eq = cur_equity(i)
        if eq < min_equity_day:
            min_equity_day = eq
        if eq <= 0:  # rachunek wyzerowany
            for t in list(open_trades):
                close_trade(t, bids[i] if t.side > 0 else asks[i], i, "margin_call")
            open_trades.clear()
            balance = eq
            equity_curve.append((tvals[i], balance))
            break

    if open_trades:
        for t in list(open_trades):
            close_trade(t, bids[n - 1] if t.side > 0 else asks[n - 1], n - 1, "end")
        open_trades.clear()
    day_min_records.append(min_equity_day)

    return _summarize(cfg.name, cfg.tf, recs, balance, day_min_records)


def _summarize(name, tf, recs: list[TradeRec], end_balance, day_mins) -> dict:
    closed = [r for r in recs if r.reason not in ("open", "swap")]
    pnls = np.array([r.pnl for r in recs])  # z komisjami wejscia
    net = float(pnls.sum())
    # PnL po trade (skladamy open+close): grupujemy sekwencyjnie
    trade_pnls = []
    # rekonstrukcja: kazde wejscie 'open' + nastepne zamkniecie tej samej strony
    # prosto: sumujemy wszystkie rekordy => net; liczba realnych transakcji:
    n_entries = sum(1 for r in recs if r.reason == "open")
    n_exits = sum(1 for r in recs if r.reason in ("sl", "tp", "trail", "be", "eod", "end", "margin_call"))
    wins = sum(1 for r in closed if r.pnl > 0)
    # per-trade zysk brutto po stronie zamkniecia (bez laczenia z open) — do hit-rate kierunkowego
    by_kind = {}
    for r in closed:
        by_kind.setdefault(r.kind, [0, 0.0])
        by_kind[r.kind][0] += 1
        by_kind[r.kind][1] += r.pnl
    # equity dzienne z minimow (do DD)
    dmin = np.array(day_mins) if day_mins else np.array([end_balance])
    max_dd = float((dmin - np.maximum.accumulate(np.maximum.accumulate(dmin))).min()) if len(dmin) else 0.0
    # lepszy DD: z krzywej equity na zamknieciach
    eqc = START_EQUITY + np.cumsum(pnls) if len(pnls) else np.array([START_EQUITY])
    peak = np.maximum.accumulate(eqc)
    dd_curve = float((eqc - peak).min()) if len(eqc) else 0.0
    long_recs = [r for r in closed if r.side > 0]
    short_recs = [r for r in closed if r.side < 0]
    return dict(
        name=name, tf=tf,
        net=net,
        roi=net / START_EQUITY * 100,
        end_balance=float(end_balance),
        n_trades=n_exits,
        win_rate=(wins / n_exits) if n_exits else 0.0,
        max_dd=dd_curve,
        min_equity=float(dmin.min()) if len(dmin) else START_EQUITY,
        net_long=float(sum(r.pnl for r in long_recs)),
        net_short=float(sum(r.pnl for r in short_recs)),
        n_long=len(long_recs), n_short=len(short_recs),
        by_kind={k: [v[0], round(v[1], 1)] for k, v in by_kind.items()},
        blown=bool(end_balance <= 0),
        trades=[(r.side, r.kind, round(r.entry, 2), round(r.exit, 2),
                 round(r.pnl, 1), r.reason) for r in closed],
        exit_reasons={rr: sum(1 for r in closed if r.reason == rr)
                      for rr in set(r.reason for r in closed)},
    )


# ------------------------- benchmark + GBM (jak w kanonie) -------------------------

def run_buyhold(ticks: pd.DataFrame, oz: int = 60) -> dict:
    g = ticks
    pnl = (g["bid"].iloc[-1] - g["ask"].iloc[0]) * oz - 2 * COMMISSION_PER_OZ_SIDE * oz
    return dict(name="BuyHold", net=float(pnl), roi=float(pnl) / START_EQUITY * 100)


def gbm_ticks_like(ticks: pd.DataFrame, seed: int) -> pd.DataFrame:
    """Syntetyczne ticki GBM vol-matched dzien-po-dniu (ta sama os czasu i spread)."""
    rng = np.random.default_rng(seed)
    out_bid = np.empty(len(ticks))
    spread = (ticks["ask"] - ticks["bid"]).to_numpy()
    bids = ticks["bid"].to_numpy()
    dates = ticks["ts"].dt.date.to_numpy()
    for d in pd.unique(dates):
        idx = np.where(dates == d)[0]
        seg = bids[idx]
        if len(seg) < 3:
            out_bid[idx] = seg
            continue
        lr = np.diff(np.log(seg))
        sigma = lr.std()
        steps = rng.standard_normal(len(seg) - 1) * sigma
        path = np.concatenate([[seg[0]], seg[0] * np.exp(np.cumsum(steps))])
        out_bid[idx] = path
    synth = ticks.copy()
    synth["bid"] = out_bid
    synth["ask"] = out_bid + spread
    return synth
