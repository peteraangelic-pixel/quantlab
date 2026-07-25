"""Amnezyjny B3 — agent bez treningu na przeszłości (pomysł usera 2026-07-19).

Decyzje WYŁĄCZNIE z okna ostatnich 60–120 minut na barach M1. Zero
pretreningu: żadna tabela Q ani parametr nie pochodzi z historii sprzed
okna. Dwa ramiona + kontrole, parametry ustalone a priori w prerejestracji
(experiments.jsonl, wpis 2026-07-19) PRZED pierwszym uruchomieniem:

* ``phase``   — deterministyczna maszyna faz odtwarzająca opis usera:
  IMPULS (silny trend okna) → WYHAMOWANIE (momentum 15 min gaśnie) →
  WAHANIE (kompresja zakresu, tłum niezdecydowany) → WYBICIE (zakres
  pęka) → wejście w kierunku wybicia;
* ``fakeout`` — jak wyżej, ale wejście dopiero po „fałszywym odbiciu":
  po wybiciu w dół mały powrót w górę (25–60% szerokości zakresu,
  ≤ 15 min), potem ponowne złamanie dołka → short (symetrycznie long);
* ``onlineq`` — Q-learning o charakterze B3 (softmax, 3 akcje), ale uczony
  W BIEGU, z zapominaniem: całe Q gaśnie mnożnikiem exp(-ln2/HALF_LIFE)
  co minutę (półżycie 90 min ⇒ pamięć efektywna ~1,5 h);
* kontrole — always-long/short/flat, MOM60, REV60, RANDOM60 (16 seedów).

Konwencja kosztowa identyczna z b3.py: pół round-turnu za jednostkę zmiany
pozycji (`|Δpos| * cost_rt / 2`). Bary bid (Open API trendbars) — jak cała
historia projektu. Sesje: przerwa w barach > GAP_MIN minut zaczyna nową
sesję; na granicy sesji wymuszony flat (agent „nie nocuje" przez lukę),
cechy liczone tylko wewnątrz sesji (bez przenoszenia pamięci przez weekend
— to też jest amnezja).
"""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

import numpy as np
import pandas as pd

from quantlab_research.deflated_sharpe import deflated_sharpe_ratio, sharpe_ratio

CANON_SEEDS = (1, 2, 3, 4, 5, 6, 7, 8, 42, 77, 123, 555, 777, 1234, 2024, 31337)
# XAUUSD/BTCUSD/EURUSD/US500 — kanon b3.py; NAS100 — mediana spreadu z nagrań
# recordera (14–18.07); USDJPY — demo streamuje sztucznie ściśnięty spread
# (0.001 JPY ≈ 0,1 pipa, artefakt jak EURUSD=0, ops/README §4), przyjmujemy
# 1,2 pipa analogicznie do konwencji EURUSD. XTIUSD nie streamuje — brak kosztu,
# symbol bez werdyktu kosztowego.
DEFAULT_COSTS = {
    "XAUUSD": 0.47,
    "BTCUSD": 20.0,
    "EURUSD": 0.00012,
    "US500": 0.60,
    "NAS100": 1.10,
    "USDJPY": 0.012,
}
GAP_MIN = 30  # luka > 30 min => nowa sesja
MINUTE_MS = 60_000


@dataclass(frozen=True)
class Params:
    """Parametry a priori z prerejestracji — NIE strojone na danych."""

    window: int = 90         # W: długość pamięci trendu (minuty)
    mom_win: int = 15        # okno „świeżego" momentum
    chop_win: int = 30       # okno zakresu wahania
    z_impulse: float = 2.0   # |z_trend| >= prog => IMPULS
    z_slow: float = 0.5      # |z15| < prog => WYHAMOWANIE
    chop_ratio: float = 1.5  # range30/(sigma1*sqrt(30)) < prog => WAHANIE
    brk_ratio: float = 0.25  # wybicie: tyle sigma30 poza zakres
    bounce_lo: float = 0.25  # fałszywe odbicie: min. część szerokości zakresu
    bounce_hi: float = 0.60  # ...i maks. część (powyżej => odwołanie)
    bounce_wait: int = 15    # minuty na odbicie po wybiciu
    take_mult: float = 2.0   # take-profit: wielokrotność szerokości zakresu
    time_stop: int = 60      # maks. czas pozycji (minuty)
    chop_timeout: int = 120  # WAHANIE bez wybicia dłużej => reset
    # onlineq:
    q_alpha: float = 0.1
    q_gamma: float = 0.9
    q_temp: float = 0.15
    q_half_life: int = 90    # minuty półżycia tabeli Q


@dataclass(frozen=True)
class Session:
    ts_ms: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray


@dataclass(frozen=True)
class Features:
    """Cechy przyczynowe: wartość w minucie t używa wyłącznie barów <= t."""

    z_trend: np.ndarray   # ret(W) / (sigma1*sqrt(W))
    z_mom: np.ndarray     # ret(mom_win) / (sigma1*sqrt(mom_win))
    chop: np.ndarray      # range(chop_win) / (sigma1_abs*sqrt(chop_win))
    sigma_abs: np.ndarray  # sigma1 * close (USD na minutę)
    valid: np.ndarray     # False w rozgrzewce okna


@dataclass(frozen=True)
class Metrics:
    gross: float
    net: float
    turnover: float
    exposure: float
    max_drawdown: float
    n_trades: int


def load_m1(data_dir: str | Path, symbol: str) -> pd.DataFrame:
    """Wczytaj bary M1 z parquetów backfillu (deduplikacja po ts)."""
    import polars as pl

    files = sorted(Path(data_dir).glob("bars-m1-*.parquet"))
    if not files:
        raise FileNotFoundError(f"brak plików bars-m1-*.parquet w {data_dir}")
    df = (
        pl.concat([pl.read_parquet(f) for f in files], how="vertical")
        .filter(pl.col("symbol") == symbol)
        .unique(subset="ts_ms", keep="first")
        .sort("ts_ms")
    )
    return df.select("ts_ms", "open", "high", "low", "close").to_pandas()


def load_m1_from_ticks(data_dir: str | Path, symbol: str) -> tuple[pd.DataFrame, float]:
    """M1 OHLC (bid) z własnych nagrań recordera + medianowy spread.

    Zwraca (bary, spread_med) — spread służy jako koszt RT w walidacji
    na realnych danych."""
    import polars as pl

    from quantlab_research.ticks import load_ticks

    t = load_ticks(data_dir).filter(
        (pl.col("symbol") == symbol)
        & pl.col("bid").is_not_null()
        & pl.col("ask").is_not_null()
    )
    spread_med = float(t.select((pl.col("ask") - pl.col("bid")).median()).item())
    bars = (
        t.with_columns(ts_ms=(pl.col("recv_ts_ms") // MINUTE_MS) * MINUTE_MS)
        .group_by("ts_ms")
        .agg(
            open=pl.col("bid").first(),
            high=pl.col("bid").max(),
            low=pl.col("bid").min(),
            close=pl.col("bid").last(),
        )
        .sort("ts_ms")
    )
    return bars.to_pandas(), spread_med


MAX_SESSION_BARS = 7 * 24 * 60  # rynki 24/7 (BTC): tnij sesję co tydzień


def split_sessions(df: pd.DataFrame, gap_min: int = GAP_MIN) -> list[Session]:
    ts = df["ts_ms"].to_numpy()
    breaks = np.flatnonzero(np.diff(ts) > gap_min * MINUTE_MS) + 1
    out: list[Session] = []
    chunks: list[np.ndarray] = []
    for chunk in np.split(np.arange(len(ts)), breaks):
        # rynki bez naturalnych luk: wymuszony podział, inaczej połówki
        # próby nie miałyby granicy sesji do cięcia
        chunks.extend(np.array_split(chunk, max(1, math.ceil(len(chunk) / MAX_SESSION_BARS))))
    for chunk in chunks:
        if len(chunk) < 3:
            continue
        sl = slice(chunk[0], chunk[-1] + 1)
        out.append(
            Session(
                ts_ms=ts[sl],
                open=df["open"].to_numpy()[sl],
                high=df["high"].to_numpy()[sl],
                low=df["low"].to_numpy()[sl],
                close=df["close"].to_numpy()[sl],
            )
        )
    return out


def compute_features(s: Session, p: Params) -> Features:
    logc = np.log(s.close)
    r1 = pd.Series(np.diff(logc, prepend=logc[0]))
    sigma1 = r1.rolling(p.window).std().to_numpy()
    sigma1 = np.where(sigma1 > 1e-8, sigma1, np.nan)

    def z(n: int) -> np.ndarray:
        ret = logc - np.concatenate([np.full(n, np.nan), logc[:-n]]) if n < len(logc) else np.full(len(logc), np.nan)
        return ret / (sigma1 * math.sqrt(n))

    hi = pd.Series(s.high).rolling(p.chop_win).max().to_numpy()
    lo = pd.Series(s.low).rolling(p.chop_win).min().to_numpy()
    sigma_abs = sigma1 * s.close
    chop = (hi - lo) / (sigma_abs * math.sqrt(p.chop_win))
    z_trend = z(p.window)
    z_mom = z(p.mom_win)
    valid = ~(np.isnan(z_trend) | np.isnan(z_mom) | np.isnan(chop))
    return Features(
        z_trend=np.nan_to_num(z_trend),
        z_mom=np.nan_to_num(z_mom),
        chop=np.nan_to_num(chop, nan=99.0),
        sigma_abs=np.nan_to_num(sigma_abs),
        valid=valid,
    )


# --- ramię A: maszyna faz -------------------------------------------------

NEUTRAL, IMPULSE, SLOWING, CHOP, AWAIT_BOUNCE, AWAIT_REBREAK, IN_TRADE = range(7)


def run_phase(
    s: Session,
    p: Params,
    fakeout: bool,
    f: Features | None = None,
    entry_gate: np.ndarray | None = None,
) -> np.ndarray:
    """Pozycje {-1,0,1} per bar; pos[t] trzymana na zwrot close[t]→close[t+1].

    `entry_gate` (bool per bar, opcjonalna): wejście w pozycję dozwolone
    tylko na barach z True (Etap 2: maska okien metronomu zmienności);
    poza bramką wybicie jest ignorowane (powrót do NEUTRAL)."""
    f = compute_features(s, p) if f is None else f
    n = len(s.close)
    pos = np.zeros(n)
    state = NEUTRAL
    trend_dir = 0
    rng_hi = rng_lo = rng_mid = width = 0.0
    chop_age = 0
    brk_dir = 0
    brk_extreme = 0.0
    bounce_seen = False
    bounce_age = 0
    entry_px = 0.0
    entry_t = -1
    trade_dir = 0

    for t in range(n):
        if not f.valid[t]:
            continue
        c = s.close[t]
        if state == NEUTRAL:
            if abs(f.z_trend[t]) >= p.z_impulse:
                trend_dir = 1 if f.z_trend[t] > 0 else -1
                state = IMPULSE
        elif state == IMPULSE:
            if abs(f.z_mom[t]) < p.z_slow:
                state = SLOWING
            elif abs(f.z_trend[t]) < 1.0:
                state = NEUTRAL
        elif state == SLOWING:
            if f.chop[t] < p.chop_ratio:
                hi = float(np.max(s.high[max(0, t - p.chop_win + 1) : t + 1]))
                lo = float(np.min(s.low[max(0, t - p.chop_win + 1) : t + 1]))
                rng_hi, rng_lo = hi, lo
                rng_mid = 0.5 * (hi + lo)
                width = max(hi - lo, 1e-9)
                chop_age = 0
                state = CHOP
            elif abs(f.z_trend[t]) >= p.z_impulse:
                state = IMPULSE
            elif abs(f.z_trend[t]) < 0.5:
                state = NEUTRAL
        elif state == CHOP:
            chop_age += 1
            brk = p.brk_ratio * f.sigma_abs[t] * math.sqrt(p.chop_win)
            if c > rng_hi + brk or c < rng_lo - brk:
                brk_dir = 1 if c > rng_hi else -1
                brk_extreme = c
                if fakeout:
                    bounce_seen = False
                    bounce_age = 0
                    state = AWAIT_BOUNCE
                elif entry_gate is None or entry_gate[t]:
                    trade_dir = brk_dir
                    entry_px = c
                    entry_t = t
                    state = IN_TRADE
                else:
                    state = NEUTRAL  # wybicie poza bramką czasową — odpuszczamy
            elif chop_age > p.chop_timeout:
                state = NEUTRAL
        elif state == AWAIT_BOUNCE:
            bounce_age += 1
            brk_extreme = max(brk_extreme, c) if brk_dir > 0 else min(brk_extreme, c)
            retrace = (brk_extreme - c) / width if brk_dir > 0 else (c - brk_extreme) / width
            if retrace > p.bounce_hi:
                state = NEUTRAL  # odbicie za głębokie — wybicie odwołane
            elif retrace >= p.bounce_lo:
                bounce_seen = True
                state = AWAIT_REBREAK
            elif bounce_age > p.bounce_wait:
                state = NEUTRAL  # odbicia nie było — wejścia nie ma (wariant fakeout)
        elif state == AWAIT_REBREAK:
            bounce_age += 1
            retrace = (brk_extreme - c) / width if brk_dir > 0 else (c - brk_extreme) / width
            if retrace > p.bounce_hi:
                state = NEUTRAL
            elif (brk_dir > 0 and c > brk_extreme) or (brk_dir < 0 and c < brk_extreme):
                if entry_gate is None or entry_gate[t]:
                    trade_dir = brk_dir
                    entry_px = c
                    entry_t = t
                    state = IN_TRADE
                else:
                    state = NEUTRAL
            elif bounce_age > 2 * p.bounce_wait:
                state = NEUTRAL
        if state == IN_TRADE:
            take = entry_px + trade_dir * p.take_mult * width
            stop_hit = (trade_dir > 0 and c <= rng_mid) or (trade_dir < 0 and c >= rng_mid)
            take_hit = (trade_dir > 0 and c >= take) or (trade_dir < 0 and c <= take)
            timed_out = t - entry_t >= p.time_stop
            if t > entry_t and (stop_hit or take_hit or timed_out):
                state = NEUTRAL
                trade_dir = 0
            else:
                pos[t] = trade_dir
    if n:
        pos[-1] = 0.0  # granica sesji: flat
    return pos


# --- ramię B: online-Q z zapominaniem -------------------------------------

ACTION = np.array([-1.0, 0.0, 1.0])


def _bucket3(x: float) -> int:
    return 0 if x < -1.0 else (2 if x > 1.0 else 1)


def state_index(f: Features, t: int, p: Params) -> int:
    return (
        _bucket3(f.z_trend[t]) * 6
        + _bucket3(f.z_mom[t]) * 2
        + (1 if f.chop[t] < p.chop_ratio else 0)
    )


def run_online_q(
    s: Session,
    p: Params,
    rng: np.random.Generator,
    q: np.ndarray,
    cost_rt: float,
    f: Features | None = None,
) -> np.ndarray:
    """Online-Q wewnątrz sesji; `q` (18x3) między sesjami NIE wędruje —
    wołający podaje świeże zera na sesję (pełna amnezja między lukami).
    Zwraca pozycje per bar."""
    f = compute_features(s, p) if f is None else f
    n = len(s.close)
    pos = np.zeros(n)
    decay = math.exp(-math.log(2.0) / p.q_half_life)
    prev_a = 1  # flat
    uniforms = rng.random(n)  # jedno losowanie na bar, tania inwersja CDF
    for t in range(n - 1):
        if not f.valid[t]:
            continue
        st = state_index(f, t, p)
        logits = q[st] / p.q_temp
        logits -= logits.max()
        prob = np.exp(logits)
        prob /= prob.sum()
        a = int(np.searchsorted(np.cumsum(prob), uniforms[t]))
        a = min(a, 2)
        pnl = ACTION[a] * (s.close[t + 1] - s.close[t])
        reward = pnl - abs(ACTION[a] - ACTION[prev_a]) * cost_rt / 2
        st_next = state_index(f, t + 1, p) if f.valid[t + 1] else st
        q[st, a] += p.q_alpha * (reward + p.q_gamma * q[st_next].max() - q[st, a])
        q *= decay
        pos[t] = ACTION[a]
        prev_a = a
    return pos


# --- kontrole -------------------------------------------------------------

def run_mom(s: Session, p: Params, sign: float) -> np.ndarray:
    logc = np.log(s.close)
    n = len(logc)
    pos = np.zeros(n)
    if n > 60:
        pos[60:] = sign * np.sign(logc[60:] - logc[:-60])
    pos[-1] = 0.0
    return pos


def run_random60(s: Session, rng: np.random.Generator) -> np.ndarray:
    n = len(s.close)
    draws = rng.integers(-1, 2, size=n // 60 + 1).astype(float)
    pos = np.repeat(draws, 60)[:n]
    pos[-1] = 0.0
    return pos


# --- ewaluacja ------------------------------------------------------------

def evaluate(sessions: list[Session], positions: list[np.ndarray], cost_rt: float) -> tuple[Metrics, np.ndarray, np.ndarray]:
    """Zwraca (Metrics, net_per_bar, ts_per_bar) po wszystkich sesjach."""
    nets: list[np.ndarray] = []
    ts_all: list[np.ndarray] = []
    gross_sum = turn_sum = expo_sum = 0.0
    bars_sum = 0
    trades = 0
    for s, pos in zip(sessions, positions):
        if len(s.close) < 2:
            continue
        gross = pos[:-1] * np.diff(s.close)
        deltas = np.abs(np.diff(pos, prepend=0.0))
        net = gross - deltas[:-1] * cost_rt / 2
        # ostatnia zmiana (zejście do flat na końcu sesji) też kosztuje:
        net[-1] -= deltas[-1] * cost_rt / 2
        nets.append(net)
        ts_all.append(s.ts_ms[:-1])
        gross_sum += float(gross.sum())
        turn_sum += float(deltas.sum())
        expo_sum += float(np.abs(pos[:-1]).sum())
        bars_sum += len(pos) - 1
        trades += int((deltas > 0).sum())
    net_all = np.concatenate(nets) if nets else np.zeros(0)
    ts_cat = np.concatenate(ts_all) if ts_all else np.zeros(0, dtype=np.int64)
    curve = np.cumsum(net_all)
    dd = 0.0 if not len(curve) else float(np.min(curve - np.maximum.accumulate(curve)))
    return (
        Metrics(
            gross=gross_sum,
            net=float(net_all.sum()),
            turnover=turn_sum,
            exposure=expo_sum / max(bars_sum, 1),
            max_drawdown=dd,
            n_trades=trades,
        ),
        net_all,
        ts_cat,
    )


def daily_returns(net: np.ndarray, ts_ms: np.ndarray) -> np.ndarray:
    if not len(net):
        return np.zeros(0)
    days = (ts_ms // 86_400_000).astype(np.int64)
    return pd.Series(net).groupby(days).sum().to_numpy()


def run_arm(
    sessions: list[Session],
    arm: str,
    p: Params,
    cost_rt: float,
    seed: int | None = None,
    feats: list[Features] | None = None,
) -> list[np.ndarray]:
    if feats is None and arm in ("phase", "fakeout", "onlineq"):
        feats = [compute_features(s, p) for s in sessions]
    if arm == "phase":
        return [run_phase(s, p, fakeout=False, f=f) for s, f in zip(sessions, feats)]
    if arm == "fakeout":
        return [run_phase(s, p, fakeout=True, f=f) for s, f in zip(sessions, feats)]
    if arm == "onlineq":
        rng = np.random.default_rng(seed)
        return [
            run_online_q(s, p, rng, np.zeros((18, 3)), cost_rt, f=f)
            for s, f in zip(sessions, feats)
        ]
    if arm == "AL":
        return [np.concatenate([np.ones(len(s.close) - 1), [0.0]]) for s in sessions]
    if arm == "AS":
        return [np.concatenate([-np.ones(len(s.close) - 1), [0.0]]) for s in sessions]
    if arm == "flat":
        return [np.zeros(len(s.close)) for s in sessions]
    if arm == "MOM60":
        return [run_mom(s, p, +1.0) for s in sessions]
    if arm == "REV60":
        return [run_mom(s, p, -1.0) for s in sessions]
    if arm == "RANDOM60":
        rng = np.random.default_rng(seed)
        return [run_random60(s, rng) for s in sessions]
    raise ValueError(f"nieznane ramię: {arm}")


SEEDED_ARMS = {"onlineq", "RANDOM60"}
ALL_ARMS = ("phase", "fakeout", "onlineq", "AL", "AS", "flat", "MOM60", "REV60", "RANDOM60")


def split_halves(sessions: list[Session]) -> tuple[list[Session], list[Session]]:
    total = sum(len(s.close) for s in sessions)
    acc = 0
    cut = len(sessions)
    for i, s in enumerate(sessions):
        acc += len(s.close)
        if acc >= total / 2:
            cut = i + 1
            break
    return sessions[:cut], sessions[cut:]


def _metrics_dict(m: Metrics, sr: float) -> dict:
    return {
        "gross": round(m.gross, 2),
        "net": round(m.net, 2),
        "turnover": round(m.turnover, 1),
        "exposure": round(m.exposure, 4),
        "max_dd": round(m.max_drawdown, 2),
        "n_trades": m.n_trades,
        "daily_sharpe": round(sr, 3) if np.isfinite(sr) else None,
    }


def run_battery(
    data_dir: str | Path,
    symbol: str,
    cost_rt: float | None = None,
    windows: Iterable[int] = (90, 60, 120),
    cost_mults: Iterable[float] = (1.0, 2.0),
    seeds: Iterable[int] = CANON_SEEDS,
) -> dict:
    cost_rt = DEFAULT_COSTS[symbol] if cost_rt is None else cost_rt
    df = load_m1(data_dir, symbol)
    return run_battery_df(df, symbol, cost_rt, windows, cost_mults, seeds)


def run_battery_df(
    df: pd.DataFrame,
    symbol: str,
    cost_rt: float,
    windows: Iterable[int] = (90, 60, 120),
    cost_mults: Iterable[float] = (1.0, 2.0),
    seeds: Iterable[int] = CANON_SEEDS,
) -> dict:
    sessions = split_sessions(df)
    halves = split_halves(sessions)
    out: dict = {
        "symbol": symbol,
        "n_bars": int(sum(len(s.close) for s in sessions)),
        "n_sessions": len(sessions),
        "span": [int(sessions[0].ts_ms[0]), int(sessions[-1].ts_ms[-1])],
        "cost_rt": cost_rt,
        "results": {},
    }
    for w in windows:
        p = Params(window=w)
        feats_by_half = [[compute_features(s, p) for s in half] for half in halves]
        for cm in cost_mults:
            cost = cost_rt * cm
            for arm in ALL_ARMS:
                if w != 90 and arm in ("AL", "AS", "flat", "MOM60", "REV60", "RANDOM60"):
                    continue  # kontrole nie zależą od W
                if cm != 1.0 and arm not in ("phase", "fakeout", "onlineq"):
                    continue  # wrażliwość kosztowa tylko dla ramion badanych
                if arm == "onlineq" and cm != 1.0 and w != 90:
                    continue  # 2x koszt dla onlineq tylko przy oknie bazowym (czas)
                key = f"{arm}_W{w}_c{cm:g}"
                halves_out = []
                for half, feats in zip(halves, feats_by_half):
                    if arm in SEEDED_ARMS:
                        ms, srs = [], []
                        for seed in seeds:
                            poss = run_arm(half, arm, p, cost, seed, feats=feats)
                            m, net, ts = evaluate(half, poss, cost)
                            dr = daily_returns(net, ts)
                            ms.append(m)
                            srs.append(sharpe_ratio(dr) if len(dr) > 2 else float("nan"))
                        med_net = float(np.median([m.net for m in ms]))
                        idx = int(np.argsort([m.net for m in ms])[len(ms) // 2])
                        halves_out.append(
                            {**_metrics_dict(ms[idx], srs[idx]), "median_net": round(med_net, 2),
                             "n_pos_seeds": int(sum(m.net > 0 for m in ms))}
                        )
                    else:
                        poss = run_arm(half, arm, p, cost, feats=feats)
                        m, net, ts = evaluate(half, poss, cost)
                        dr = daily_returns(net, ts)
                        sr = sharpe_ratio(dr) if len(dr) > 2 else float("nan")
                        halves_out.append(_metrics_dict(m, sr))
                out["results"][key] = {"half1": halves_out[0], "half2": halves_out[1]}
    return out


def cli() -> None:
    ap = argparse.ArgumentParser(description="Amnezyjny B3 — bateria na M1")
    ap.add_argument("data_dir")
    ap.add_argument("--symbol", default="XAUUSD")
    ap.add_argument("--cost", type=float, default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    res = run_battery(args.data_dir, args.symbol, cost_rt=args.cost)
    text = json.dumps(res, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"zapisano {args.out}")
    kluczowe = {k: v for k, v in res["results"].items() if k.startswith(("phase", "fakeout", "onlineq")) or "_W90_c1" in k}
    for k, v in kluczowe.items():
        h1, h2 = v["half1"], v["half2"]
        print(f"{k:24s} | h1 net {h1['net']:>10.2f} (trades {h1['n_trades']:>5}) | h2 net {h2['net']:>10.2f} (trades {h2['n_trades']:>5})")


if __name__ == "__main__":
    cli()
