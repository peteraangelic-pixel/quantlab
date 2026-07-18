"""B3 (Q-learning softmax na sygnałach międzyrynkowych) — port kanoniczny.

Pochodzenie: seria eksperymentów 10–14 z arena/ (b_evolved.py,
b3_full_battery.py) oraz niezależne laboratorium
``C:\\Users\\Vizua\\Documents\\sqlite super\\b3-research-lab`` (b3_lab.py).
Pełna specyfikacja mechanizmu: SPECYFIKACJA_B3_I_HYBRYDY.md w tamtym
katalogu. Ten moduł jest wiernym portem z dwiema świadomymi różnicami
względem b3_full_battery.py:

* kolejność sygnałów w stanie jest jawna per cel (``SIGNAL_ORDER``) i dla
  każdego celu odpowiada wywołaniom z b3_full_battery.py — b3_lab.py brał
  kolejność ze słownika plików, przez co stany dla celu BTCUSD miały inne
  indeksy bitów i pojedyncze seedy nie były porównywalne z areną;
* sizing hybrydy indeksuje zmienność indeksem GLOBALNYM bara (naprawa buga
  potwierdzonego w WYNIKI_HYBRYDA_BUGFIX.md; czyste B3 nie używa sizingu,
  więc kotwice B3 pozostają nienaruszone).

Kotwice replikacji (muszą się zgadzać co do centa, patrz testy):
* XAUUSD seed 42, protokół legacy: brutto +1616.15, netto +1131.69, 1991
  zmian pozycji;
* BTCUSD (sygnały EURUSD, US500, XAUUSD) seedy 1/42/555: mediana brutto
  +7173.38, netto +4753.38 (komórka T3 z eksp. 14).

Nowe ramiona (NIE zmieniają kontroli):
* ``b3_cost`` — koszt zmiany pozycji wliczony do nagrody treningowej
  (+ opcjonalna kara lambda za obrót);
* ``hybrid_continuous`` — przyczynowy sizing 1/vol (clip 0.25–2.0), każda
  zmiana rozmiaru pozycji płaci koszt w ewaluacji.

Benchmarki obowiązkowe: always-long, always-short, always-flat oraz pasywne
vol-targetowane always-long (binarny i ciągły, z kosztem każdego rebalansu).
Werdykt komórki wymaga DSR (deflated_sharpe.py) z n_trials pokrywającym całą
rodzinę B (~50 komórek historycznych + bieżące).
"""
from __future__ import annotations

import argparse
import hashlib
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Literal

import numpy as np
import pandas as pd

from quantlab_research.deflated_sharpe import deflated_sharpe_ratio, probabilistic_sharpe_ratio, sharpe_ratio

ACTION = np.array([-1.0, 0.0, 1.0])
N_ACTIONS = 3
N_AGENTS = 48
TOP_PARENTS = 5
POPULATION_EPOCHS = 4
CHILD_EPOCHS = 2
N_FINALISTS = 8

HISTORY_DIR = Path(__file__).resolve().parents[1] / "data" / "history"
DEFAULT_FILES = {
    "XAUUSD": HISTORY_DIR / "xauusd-h1-bid-2022-01-01-2026-07-10.csv",
    "EURUSD": HISTORY_DIR / "eurusd_h1_bid_20150101_20260715.csv",
    "US500": HISTORY_DIR / "usa500idxusd_h1_bid_20150101_20260715.csv",
    "BTCUSD": HISTORY_DIR / "btcusd_h1_bid_20180101_20260715.csv",
}
# Kolejność bitów stanu per cel — dokładnie jak wywołania battery() w
# b3_full_battery.py (dla celu XAUUSD: GOLD_SIG).
SIGNAL_ORDER = {
    "XAUUSD": ("EURUSD", "US500", "BTCUSD"),
    "BTCUSD": ("EURUSD", "US500", "XAUUSD"),
    "US500": ("EURUSD", "BTCUSD", "XAUUSD"),
    "EURUSD": ("US500", "BTCUSD", "XAUUSD"),
}
DEFAULT_COSTS = {"XAUUSD": 0.47, "EURUSD": 0.00012, "US500": 0.60, "BTCUSD": 20.0}
# SHA-256 surowych plików arena.ai (HASHE_PLIKOW_ARENA.md) — inna zawartość
# pliku któregokolwiek rynku zmienia wspólną oś czasu i wszystkie trajektorie.
ARENA_SHA256 = {
    "XAUUSD": "1520b1bfa73754430773b0481bff44a5be90a05c871f23226eaefccde9eb0135",
    "EURUSD": "a013e0d3184e69dd239577aa5732507eb101a9fb787b582a2b621de0837f582c",
    "US500": "5317d8d83aa69f2f9e633476db05856e7d8841d6fe7bc24cd36c41d409a06c1c",
    "BTCUSD": "99fdd12801842b41ab43b8cc28c5e907228b1e00ecc11fe9ab0e3edb3875c4aa",
}

Sizing = Literal["none", "binary", "continuous"]


@dataclass(frozen=True)
class Arm:
    """Konfiguracja wariantu; b3/hybrid_binary są zamrożonymi kontrolami."""

    name: str
    sizing: Sizing = "none"
    cost_in_reward: float = 0.0  # koszt RT/jedn. wliczany do nagrody treningu
    turnover_lambda: float = 0.0  # dodatkowa kara za jednostkę zmiany pozycji


B3 = Arm("b3")
HYBRID_BINARY = Arm("hybrid_binary", sizing="binary")


@dataclass(frozen=True)
class Market:
    target: str
    signals: tuple[str, ...]
    index: pd.DatetimeIndex
    state: np.ndarray
    forward_pnl: np.ndarray
    high_vol: np.ndarray
    inverse_vol_size: np.ndarray
    cost_round_turn: float


@dataclass(frozen=True)
class Metrics:
    gross: float
    net: float
    turnover: float  # jednostki kosztowanego obrotu (legacy: liczba zmian akcji)
    exposure: float
    max_drawdown: float


@dataclass(frozen=True)
class TournamentResult:
    median: Metrics
    members: tuple[Metrics, ...]
    q_tables: tuple[np.ndarray, ...] = field(default=(), compare=False)
    validation_net: float = float("nan")  # strict: mediana netto finalistów na walidacji


def read_close(path: Path, label: str) -> pd.DataFrame:
    """Wczytaj CSV OHLC bid i usuń syntetyczne płaskie bary (O==H==L==C)."""
    if not path.is_file():
        raise FileNotFoundError(f"Brak pliku {label}: {path}")
    frame = pd.read_csv(path)
    normalized = {column.lower(): column for column in frame.columns}
    if "timestamp" in normalized:
        frame["ts"] = pd.to_datetime(frame[normalized["timestamp"]], unit="ms", utc=True)
    elif "gmt time" in normalized:
        frame["ts"] = pd.to_datetime(frame[normalized["gmt time"]], format="%d.%m.%Y %H:%M:%S.%f", utc=True)
    else:
        raise ValueError(f"{path}: potrzebna kolumna 'timestamp' (Unix ms) albo 'Gmt time'")
    try:
        open_, high, low, close = (normalized[name] for name in ("open", "high", "low", "close"))
    except KeyError as error:
        raise ValueError(f"{path}: brak kolumn OHLC") from error
    flat = (frame[open_] == frame[high]) & (frame[high] == frame[low]) & (frame[low] == frame[close])
    return frame.loc[~flat, ["ts", close]].rename(columns={close: label}).set_index("ts")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def arena_hash_status(files: dict[str, Path] = DEFAULT_FILES) -> dict[str, bool]:
    return {name: sha256_file(path).lower() == ARENA_SHA256[name] for name, path in files.items()}


def prepare_market(target: str, files: dict[str, Path] = DEFAULT_FILES) -> Market:
    """Zbuduj 16-stanowe wejście B3 dla celu i trzech pozostałych rynków."""
    if target not in SIGNAL_ORDER:
        raise ValueError(f"Nieznany cel {target!r}; wybierz z {sorted(SIGNAL_ORDER)}")
    signals = SIGNAL_ORDER[target]
    closes = {name: read_close(files[name], name) for name in (target, *signals)}
    aligned = closes[target].join([closes[name] for name in signals], how="inner").dropna()
    if len(aligned) < 2_000:
        raise ValueError(f"Tylko {len(aligned)} wspólnych barów — za mało")

    close = aligned[target].to_numpy(dtype=float)
    forward_pnl = np.empty(len(close), dtype=float)
    forward_pnl[:-1] = np.diff(close)
    forward_pnl[-1] = 0.0  # ostatni bar nie ma następnej ceny i nie jest handlowany

    state = ((aligned.index.hour >= 12) & (aligned.index.hour <= 15)).astype(np.int8)
    for signal in signals:
        momentum_positive = (aligned[signal].pct_change(24).fillna(0.0).to_numpy() > 0).astype(np.int8)
        state = state * 2 + momentum_positive

    log_returns = np.diff(np.log(close), prepend=np.log(close[0]))
    volatility = pd.Series(log_returns).rolling(48).std()
    volatility_median = volatility.rolling(500, min_periods=100).median()
    # Póki mediana nie istnieje (min_periods), traktujemy zmienność jako
    # "niską" dopiero po jej poznaniu: fillna(inf) daje high_vol=False.
    high_vol = (volatility.fillna(0.0) > volatility_median.fillna(np.inf)).to_numpy(dtype=bool)
    inverse_vol_size = (
        (volatility_median / volatility).replace([np.inf, -np.inf], np.nan).fillna(1.0).clip(0.25, 2.0).to_numpy(dtype=float)
    )
    return Market(target, signals, aligned.index, state.astype(np.int8), forward_pnl, high_vol, inverse_vol_size, DEFAULT_COSTS[target])


def _softmax(values: np.ndarray, temperature: float) -> np.ndarray:
    scaled = values / max(float(temperature), 0.01)
    scaled = scaled - scaled.max()
    weights = np.exp(scaled)
    return weights / weights.sum()


def _size(market: Market, t: int, sizing: Sizing) -> float:
    if sizing == "binary":
        return 0.5 if market.high_vol[t] else 1.5
    if sizing == "continuous":
        return float(market.inverse_vol_size[t])
    return 1.0


def train_q(
    q: np.ndarray,
    market: Market,
    start: int,
    stop: int,
    hyper: tuple[float, float, float, float],
    rng: np.random.Generator,
    epochs: int,
    arm: Arm,
) -> np.ndarray:
    """Softmax Q-learning na indeksach globalnych barów.

    Dla ramion kontrolnych (cost_in_reward=0, lambda=0) zużycie RNG i
    aktualizacje są bit-w-bit identyczne z b3_full_battery.py — dodatkowe
    człony nagrody są wtedy zerem, a pozycja poprzednia nie wpływa na nic.
    """
    learning_rate, _epsilon_unused, gamma, temperature = hyper
    charge = arm.cost_in_reward / 2 + arm.turnover_lambda
    for _ in range(epochs):
        previous_position = 0.0  # start epoki: flat
        for t in range(start, stop - 1):
            s, next_s = market.state[t], market.state[t + 1]
            # Bit-w-bit odpowiednik rng.choice(3, p=softmax): Generator.choice
            # z wektorem p robi cdf=cumsum(p); cdf/=cdf[-1]; u=random();
            # searchsorted(side="right"). Ta forma jest ~5x szybsza (omija
            # walidację choice) i konsumuje IDENTYCZNIE jeden double ze
            # strumienia — parytet sprawdza test_sampler_bitowo_rowny_choice.
            cdf = np.cumsum(_softmax(q[s], temperature))
            cdf /= cdf[-1]
            action = int(np.searchsorted(cdf, rng.random(), side="right"))
            position = ACTION[action] * _size(market, t, arm.sizing)
            reward = position * market.forward_pnl[t] - charge * abs(position - previous_position)
            q[s, action] += learning_rate * (reward + gamma * q[next_s].max() - q[s, action])
            previous_position = position
    return q


def _evaluate_arrays(q: np.ndarray, market: Market, start: int, stop: int, arm: Arm) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(brutto per bar, jednostki kosztowanego obrotu per bar, pozycje).

    Semantyka legacy: kosztowana jest ZMIANA AKCJI (pół round-turnu za
    każdą, prev startuje z flat), niezależnie od rozmiaru — dokładnie jak
    w b_evolved/battery. Dla sizingu ciągłego (nowe ramię) kosztowana jest
    zmiana POZYCJI w jednostkach instrumentu — uczciwszy model, raportowany
    osobno i nieporównywalny wprost z legacy.
    """
    bars = max(stop - start - 1, 0)
    if bars == 0:
        empty = np.zeros(0)
        return empty, empty, empty
    states = market.state[start : stop - 1].astype(np.int64)
    actions = np.argmax(q[states], axis=1)
    if arm.sizing == "binary":
        sizes = np.where(market.high_vol[start : stop - 1], 0.5, 1.5)
    elif arm.sizing == "continuous":
        sizes = market.inverse_vol_size[start : stop - 1]
    else:
        sizes = np.ones(bars)
    positions = ACTION[actions] * sizes
    gross_series = positions * market.forward_pnl[start : stop - 1]
    if arm.sizing == "continuous":
        deltas = np.abs(np.diff(positions, prepend=0.0))
    else:
        deltas = (actions != np.concatenate(([1], actions[:-1]))).astype(float)
    return gross_series, deltas, positions


def evaluate_returns(q: np.ndarray, market: Market, start: int, stop: int, arm: Arm) -> np.ndarray:
    """Szereg netto-PnL per bar (brutto minus koszt obrotu w barze)."""
    gross_series, deltas, _ = _evaluate_arrays(q, market, start, stop, arm)
    return gross_series - deltas * market.cost_round_turn / 2


def evaluate_q(q: np.ndarray, market: Market, start: int, stop: int, arm: Arm) -> Metrics:
    """Zachłanna ewaluacja OOS; agregaty zgodne co do centa z battery."""
    gross_series, deltas, positions = _evaluate_arrays(q, market, start, stop, arm)
    net_series = gross_series - deltas * market.cost_round_turn / 2
    gross = float(gross_series.sum())
    net = float(net_series.sum())
    curve = np.cumsum(net_series)
    drawdown = 0.0 if not len(curve) else float(np.min(curve - np.maximum.accumulate(curve)))
    bars = max(stop - start - 1, 1)
    exposure = float(positions.sum() / bars) if len(positions) else 0.0
    return Metrics(gross, net, float(deltas.sum()), exposure, drawdown)


def _median_metrics(metrics: Iterable[Metrics]) -> Metrics:
    values = tuple(metrics)
    return Metrics(*(float(np.median([getattr(m, field_name) for m in values])) for field_name in Metrics.__dataclass_fields__))


def run_legacy_tournament(market: Market, seed: int, arm: Arm) -> TournamentResult:
    """Protokół eksp. 13/14: ćwiartka 1 → liga, ćwiartka 2 → dzieci, połowa 2 → OOS."""
    n = len(market.state)
    return run_windowed_tournament(market, seed, arm, n // 4, n // 2, n)


def run_windowed_tournament(market: Market, seed: int, arm: Arm, q1: int, half: int, end: int) -> TournamentResult:
    """Jak legacy, ale z jawnymi granicami (train | douczanie | OOS)."""
    rng = np.random.default_rng(seed)
    population: list[tuple[float, np.ndarray, tuple[float, float, float, float]]] = []
    for i in range(N_AGENTS):
        hyper = (rng.uniform(0.01, 0.3), rng.uniform(0.02, 0.3), rng.uniform(0.0, 0.95), rng.uniform(0.05, 1.0))
        q = train_q(np.zeros((16, N_ACTIONS)), market, 0, q1, hyper, np.random.default_rng(seed + i), POPULATION_EPOCHS, arm)
        population.append((evaluate_q(q, market, 0, q1, arm).gross, q, hyper))
    population.sort(key=lambda item: -item[0])

    children: list[tuple[float, np.ndarray]] = []
    for i in range(N_AGENTS):
        parent_a, parent_b = rng.choice(TOP_PARENTS, 2, replace=False)
        alpha = rng.uniform(0.3, 0.7)
        child = alpha * population[parent_a][1] + (1 - alpha) * population[parent_b][1]
        child += rng.normal(0, 0.05 * (np.abs(child).mean() + 1e-9), child.shape)
        hyper = population[parent_a][2] if rng.random() < 0.5 else population[parent_b][2]
        child = train_q(child, market, q1, half, hyper, np.random.default_rng(9000 + i), CHILD_EPOCHS, arm)
        children.append((evaluate_q(child, market, q1, half, arm).gross, child))
    children.sort(key=lambda item: -item[0])
    finalists = tuple(q for _, q in children[:N_FINALISTS])
    results = tuple(evaluate_q(q, market, half, end, arm) for q in finalists)
    return TournamentResult(_median_metrics(results), results, finalists)


def run_strict_tournament(market: Market, seed: int, arm: Arm, test_start: int, test_stop: int) -> TournamentResult:
    """Wariant odporny na wyciek: trening → selekcja na walidacji → nietknięty test."""
    if not 0 < test_start < test_stop <= len(market.state):
        raise ValueError("nieprawidłowe okno testowe")
    validation_start = max(100, int(test_start * 0.75))
    rng = np.random.default_rng(seed)
    population: list[tuple[float, np.ndarray, tuple[float, float, float, float]]] = []
    for i in range(N_AGENTS):
        hyper = (rng.uniform(0.01, 0.3), rng.uniform(0.02, 0.3), rng.uniform(0.0, 0.95), rng.uniform(0.05, 1.0))
        q = train_q(np.zeros((16, N_ACTIONS)), market, 0, validation_start, hyper, np.random.default_rng(seed + i), POPULATION_EPOCHS, arm)
        population.append((evaluate_q(q, market, validation_start, test_start, arm).net, q, hyper))
    population.sort(key=lambda item: -item[0])
    children: list[tuple[float, np.ndarray]] = []
    for _ in range(N_AGENTS):
        parent_a, parent_b = rng.choice(TOP_PARENTS, 2, replace=False)
        alpha = rng.uniform(0.3, 0.7)
        child = alpha * population[parent_a][1] + (1 - alpha) * population[parent_b][1]
        child += rng.normal(0, 0.05 * (np.abs(child).mean() + 1e-9), child.shape)
        children.append((evaluate_q(child, market, validation_start, test_start, arm).net, child))
    children.sort(key=lambda item: -item[0])
    finalists = tuple(q for _, q in children[:N_FINALISTS])
    validation_net = float(np.median([score for score, _ in children[:N_FINALISTS]]))
    results = tuple(evaluate_q(q, market, test_start, test_stop, arm) for q in finalists)
    return TournamentResult(_median_metrics(results), results, finalists, validation_net)


def slice_market(market: Market, start: int, stop: int) -> Market:
    """Wytnij podokres. Wskaźniki (vol, mediana) liczone na PEŁNEJ historii
    przed cięciem są przyczynowe, więc zachowują „rozgrzane" okna kroczące."""
    return Market(
        market.target,
        market.signals,
        market.index[start:stop],
        market.state[start:stop],
        market.forward_pnl[start:stop],
        market.high_vol[start:stop],
        market.inverse_vol_size[start:stop],
        market.cost_round_turn,
    )


def market_from_date(market: Market, start_date: str) -> Market:
    start = int(market.index.searchsorted(pd.Timestamp(start_date, tz="UTC")))
    if len(market.state) - start < 1_000:
        raise ValueError(f"Po {start_date} zostaje {len(market.state) - start} barów — za mało")
    return slice_market(market, start, len(market.state))


def fixed_policy(action_index: int) -> np.ndarray:
    q = np.zeros((16, N_ACTIONS))
    q[:, action_index] = 1.0
    return q


def always_long(market: Market, start: int, stop: int) -> Metrics:
    return evaluate_q(fixed_policy(2), market, start, stop, B3)


def always_short(market: Market, start: int, stop: int) -> Metrics:
    return evaluate_q(fixed_policy(0), market, start, stop, B3)


def always_flat(market: Market, start: int, stop: int) -> Metrics:
    return evaluate_q(fixed_policy(1), market, start, stop, B3)


def vol_targeted_al(market: Market, start: int, stop: int, continuous: bool, charge_rebalances: bool) -> Metrics:
    """Pasywny long z sizingiem zmienności — benchmark izolujący sizing od RL."""
    previous_position = 0.0
    gross, net, turnover, exposure = 0.0, 0.0, 0.0, 0.0
    curve: list[float] = []
    for t in range(start, stop - 1):
        position = market.inverse_vol_size[t] if continuous else (0.5 if market.high_vol[t] else 1.5)
        cost_units = abs(position - previous_position) if charge_rebalances else float(t == start)
        pnl = position * market.forward_pnl[t]
        gross += pnl
        net += pnl - cost_units * market.cost_round_turn / 2
        turnover += cost_units
        exposure += position
        curve.append(net)
        previous_position = position
    drawdown = 0.0 if not curve else float(np.min(np.asarray(curve) - np.maximum.accumulate(curve)))
    bars = max(stop - start - 1, 1)
    return Metrics(gross, net, float(turnover), exposure / bars, drawdown)


def median_member_returns(result: TournamentResult, market: Market, start: int, stop: int, arm: Arm) -> np.ndarray:
    """Szereg zwrotów finalisty o MEDIANOWYM netto (dolna mediana) — do DSR."""
    nets = [member.net for member in result.members]
    order = np.argsort(nets)
    median_index = int(order[(len(order) - 1) // 2])
    return evaluate_returns(result.q_tables[median_index], market, start, stop, arm)


# ---------------------------------------------------------------------------
# Kanon BTC (protokół z SPECYFIKACJA_B3_I_HYBRYDY.md §7 i NOTA_BTC_REPLIKACJA)
# ---------------------------------------------------------------------------

CANON_SEEDS = (1, 2, 3, 4, 5, 6, 7, 8, 42, 77, 123, 555, 777, 1234, 2024, 31337)
# Rodzina B ma ~50 historycznych komorek (WYNIKI_HYBRYDA_BUGFIX.md) + 4 okna
# kanonu; deflacja liczona konserwatywnie na 64 probach (prerejestrowane).
N_TRIALS_FAMILY = 64
# Okna (q1, half, end) jako ułamki n: baza eksp. 13/14, dłuższy OOS z T2,
# oraz dwa przesunięte okna finalne w stylu T4.
CANON_WINDOWS = {
    "base_2024plus": (0.25, 0.5, 1.0),
    "long_2023plus": (1 / 6, 1 / 3, 1.0),
    "final_q3": (0.25, 0.5, 0.75),
    "final_q4": (0.5, 0.75, 1.0),
}


def _canon_cell(args: tuple[str, str, int, str, tuple[tuple[str, str], ...] | None, str | None]) -> dict:
    target, window_name, seed, arm_name, files_items, start_date = args
    files = {name: Path(path) for name, path in files_items} if files_items else DEFAULT_FILES
    market = prepare_market(target, files)
    if start_date:
        market = market_from_date(market, start_date)
    n = len(market.state)
    f_q1, f_half, f_end = CANON_WINDOWS[window_name]
    q1, half, end = int(n * f_q1), int(n * f_half), int(n * f_end)
    arm = {"b3": B3, "hybrid_binary": HYBRID_BINARY}[arm_name]
    result = run_windowed_tournament(market, seed, arm, q1, half, end)
    returns = median_member_returns(result, market, half, end, arm)
    m = result.median
    return {
        "target": target,
        "window": window_name,
        "seed": seed,
        "arm": arm_name,
        "oos_start": str(market.index[half].date()),
        "oos_end": str(market.index[end - 1].date()),
        "gross": round(m.gross, 2),
        "net": round(m.net, 2),
        "turnover": m.turnover,
        "exposure": round(m.exposure, 4),
        "max_drawdown": round(m.max_drawdown, 2),
        "sharpe_hourly": round(sharpe_ratio(returns), 6) if len(returns) else 0.0,
        "_returns": returns,
    }


def run_canon(
    target: str,
    seeds: tuple[int, ...],
    arms: tuple[str, ...],
    workers: int,
    out_path: Path,
    files: dict[str, Path] | None = None,
    n_trials: int = N_TRIALS_FAMILY,
    start_date: str | None = None,
) -> dict:
    files = files or DEFAULT_FILES
    market = prepare_market(target, files)
    if start_date:
        market = market_from_date(market, start_date)
    n = len(market.state)
    windows = {}
    for name, (f_q1, f_half, f_end) in CANON_WINDOWS.items():
        q1, half, end = int(n * f_q1), int(n * f_half), int(n * f_end)
        windows[name] = {
            "oos_start": str(market.index[half].date()),
            "oos_end": str(market.index[end - 1].date()),
            "always_long": always_long(market, half, end).__dict__,
            "always_short": always_short(market, half, end).__dict__,
            "always_flat": always_flat(market, half, end).__dict__,
            "vol_al_binary_costed": vol_targeted_al(market, half, end, continuous=False, charge_rebalances=True).__dict__,
            "vol_al_continuous_costed": vol_targeted_al(market, half, end, continuous=True, charge_rebalances=True).__dict__,
        }
    files_items = tuple((name, str(path)) for name, path in files.items()) if files is not DEFAULT_FILES else None
    jobs = [(target, window, seed, arm, files_items, start_date) for window in CANON_WINDOWS for seed in seeds for arm in arms]
    if workers > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            cells = list(pool.map(_canon_cell, jobs))
    else:
        cells = [_canon_cell(job) for job in jobs]

    cost = market.cost_round_turn
    for cell in cells:
        # Koszty naliczane sa wylacznie w ewaluacji, a selekcja legacy idzie po
        # brutto, wiec wrazliwosc kosztowa to czysta arytmetyka na obrocie.
        cell["net_cost2x"] = round(cell["gross"] - cell["turnover"] * (2 * cost) / 2, 2)
        cell["net_cost3x"] = round(cell["gross"] - cell["turnover"] * (3 * cost) / 2, 2)

    dsr_summary: dict[str, dict] = {}
    for window in CANON_WINDOWS:
        for arm_name in arms:
            group = [c for c in cells if c["window"] == window and c["arm"] == arm_name]
            if not group:
                continue
            nets = [c["net"] for c in group]
            sharpes = np.array([c["sharpe_hourly"] for c in group], dtype=float)
            order = np.argsort(nets)
            median_cell = group[int(order[(len(order) - 1) // 2])]
            variance_trials = float(np.var(sharpes, ddof=1)) if len(sharpes) > 1 else 0.0
            returns = np.asarray(median_cell["_returns"], dtype=float)
            degenerate = len(returns) < 2 or float(returns.std(ddof=1)) == 0.0
            dsr = 0.0 if degenerate or variance_trials <= 0 else deflated_sharpe_ratio(returns, n_trials, variance_trials)
            psr = 0.0 if degenerate else probabilistic_sharpe_ratio(returns)
            dsr_summary[f"{window}/{arm_name}"] = {
                "median_seed": median_cell["seed"],
                "median_net": float(np.median(nets)),
                "seeds_net_positive": int(sum(1 for x in nets if x > 0)),
                "seeds_total": len(nets),
                "sharpe_median_seed": median_cell["sharpe_hourly"],
                "sharpe_spread_var": variance_trials,
                "psr_median_seed": round(float(psr), 4),
                "dsr_median_seed": round(float(dsr), 4),
                "n_trials": n_trials,
            }
    for cell in cells:
        del cell["_returns"]

    payload = {
        "target": target,
        "n_bars": n,
        "files_sha256": {name: sha256_file(path) for name, path in files.items()},
        "hash_status": arena_hash_status(files) if set(files) == set(ARENA_SHA256) else {},
        "seeds": list(seeds),
        "arms": list(arms),
        "cost_round_turn": cost,
        "benchmarks": windows,
        "dsr": dsr_summary,
        "cells": cells,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    return payload


# ---------------------------------------------------------------------------
# Ulepszenia (PLAN_ULEPSZEN_B3.md) — osobne ramiona, kontrole zamrożone
# ---------------------------------------------------------------------------

IMPROVE_SEEDS = (1, 42, 555, 777, 2024)
LAMBDA_MULTS = (0, 1, 4)  # kara za obrót jako wielokrotność (koszt_RT/2)
HYBRID_CONTINUOUS = Arm("hybrid_continuous", sizing="continuous")


def improve_arms(cost_round_turn: float) -> dict[str, Arm]:
    arms: dict[str, Arm] = {"b3": B3, "hybrid_binary": HYBRID_BINARY, "hybrid_continuous": HYBRID_CONTINUOUS}
    for mult in LAMBDA_MULTS:
        arms[f"b3_cost_l{mult}"] = Arm(
            f"b3_cost_l{mult}", cost_in_reward=cost_round_turn, turnover_lambda=mult * cost_round_turn / 2
        )
    return arms


def improve_folds(n: int) -> dict[str, tuple[int, int]]:
    return {"fold1": (n * 3 // 5, n * 4 // 5), "fold2": (n * 4 // 5, n)}


def _improve_cell(args: tuple[str, str, int, str]) -> dict:
    target, fold_name, seed, arm_name = args
    market = prepare_market(target)
    arm = improve_arms(market.cost_round_turn)[arm_name]
    test_start, test_stop = improve_folds(len(market.state))[fold_name]
    result = run_strict_tournament(market, seed, arm, test_start, test_stop)
    m = result.median
    return {
        "target": target,
        "fold": fold_name,
        "seed": seed,
        "arm": arm_name,
        "test_start": str(market.index[test_start].date()),
        "test_end": str(market.index[test_stop - 1].date()),
        "validation_net": round(result.validation_net, 2),
        "gross": round(m.gross, 2),
        "net": round(m.net, 2),
        "turnover": m.turnover,
        "exposure": round(m.exposure, 4),
        "max_drawdown": round(m.max_drawdown, 2),
    }


def run_improve(targets: tuple[str, ...], seeds: tuple[int, ...], workers: int, out_path: Path) -> dict:
    per_target: dict[str, dict] = {}
    jobs: list[tuple[str, str, int, str]] = []
    for target in targets:
        market = prepare_market(target)
        n = len(market.state)
        arm_names = tuple(improve_arms(market.cost_round_turn))
        folds = {}
        for fold_name, (test_start, test_stop) in improve_folds(n).items():
            folds[fold_name] = {
                "test_start": str(market.index[test_start].date()),
                "test_end": str(market.index[test_stop - 1].date()),
                "always_long": always_long(market, test_start, test_stop).__dict__,
                "always_flat": always_flat(market, test_start, test_stop).__dict__,
                "always_short": always_short(market, test_start, test_stop).__dict__,
                "vol_al_binary_costed": vol_targeted_al(market, test_start, test_stop, continuous=False, charge_rebalances=True).__dict__,
                "vol_al_continuous_costed": vol_targeted_al(market, test_start, test_stop, continuous=True, charge_rebalances=True).__dict__,
            }
            jobs.extend((target, fold_name, seed, arm_name) for seed in seeds for arm_name in arm_names)
        per_target[target] = {"benchmarks": folds, "arms": list(arm_names)}
    if workers > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            cells = list(pool.map(_improve_cell, jobs))
    else:
        cells = [_improve_cell(job) for job in jobs]

    # Wybór lambdy B3-C: WYŁĄCZNIE mediana walidacyjna po seedach (test nietknięty).
    lambda_choice: dict[str, dict] = {}
    for target in targets:
        for fold_name in ("fold1", "fold2"):
            scores = {}
            for mult in LAMBDA_MULTS:
                arm_name = f"b3_cost_l{mult}"
                vals = [c["validation_net"] for c in cells if c["target"] == target and c["fold"] == fold_name and c["arm"] == arm_name]
                scores[arm_name] = float(np.median(vals)) if vals else float("nan")
            chosen = max(scores, key=lambda k: scores[k])
            lambda_choice[f"{target}/{fold_name}"] = {"validation_medians": scores, "chosen": chosen}

    payload = {
        "targets": {t: per_target[t] for t in targets},
        "seeds": list(seeds),
        "lambda_choice": lambda_choice,
        "cells": cells,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    return payload


def cli() -> None:
    parser = argparse.ArgumentParser(description="B3 — port kanoniczny i kanon BTC")
    sub = parser.add_subparsers(dest="command", required=True)

    anchors = sub.add_parser("anchors", help="weryfikacja kotwic replikacji")
    anchors.add_argument("--require-arena-hashes", action="store_true")

    canon = sub.add_parser("canon", help="deep-dive celu wg kanonu (seedy × okna × benchmarki)")
    canon.add_argument("--target", default="BTCUSD", choices=tuple(SIGNAL_ORDER))
    canon.add_argument("--seeds", default=",".join(str(s) for s in CANON_SEEDS))
    canon.add_argument("--arms", default="b3")
    canon.add_argument("--workers", type=int, default=8)
    canon.add_argument("--xauusd-file", default=None, help="podmiana pliku XAUUSD (np. długa historia 2004-2026)")
    canon.add_argument("--start-date", default=None, help="utnij oś do barów od tej daty (np. 2026-01-01)")
    canon.add_argument("--n-trials", type=int, default=N_TRIALS_FAMILY)
    canon.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "reports" / "b3" / "canon.json"))

    improve = sub.add_parser("improve", help="ramiona ulepszeń (strict; kontrole zamrożone)")
    improve.add_argument("--targets", default="XAUUSD,BTCUSD")
    improve.add_argument("--seeds", default=",".join(str(s) for s in IMPROVE_SEEDS))
    improve.add_argument("--workers", type=int, default=8)
    improve.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "reports" / "b3" / "improve.json"))
    args = parser.parse_args()

    if args.command == "anchors":
        status = arena_hash_status()
        print("manifest arena: " + ", ".join(f"{k}={'MATCH' if v else 'MISMATCH'}" for k, v in status.items()))
        if args.require_arena_hashes and not all(status.values()):
            raise SystemExit("Pliki niekanoniczne — kotwice nie mają sensu.")
        market = prepare_market("XAUUSD")
        result = run_legacy_tournament(market, 42, B3).median
        print(f"XAUUSD seed42: brutto {result.gross:+.2f} netto {result.net:+.2f} zmiany {result.turnover:.0f} (kotwica +1616.15 / +1131.69 / 1991)")
        btc = prepare_market("BTCUSD")
        nets, grosses = [], []
        for seed in (1, 42, 555):
            m = run_legacy_tournament(btc, seed, B3).median
            grosses.append(m.gross)
            nets.append(m.net)
            print(f"BTCUSD seed{seed}: brutto {m.gross:+.2f} netto {m.net:+.2f} zmiany {m.turnover:.0f}")
        print(f"BTCUSD mediana 3 seedów: brutto {np.median(grosses):+.2f} netto {np.median(nets):+.2f} (eksp. 14: +7173 / +4753)")
    elif args.command == "canon":
        seeds = tuple(int(s) for s in args.seeds.split(","))
        arms = tuple(args.arms.split(","))
        files = dict(DEFAULT_FILES)
        if args.xauusd_file:
            files["XAUUSD"] = Path(args.xauusd_file)
        payload = run_canon(args.target, seeds, arms, args.workers, Path(args.out), files, args.n_trials, args.start_date)
        for window, bench in payload["benchmarks"].items():
            print(f"[{window}] OOS {bench['oos_start']}..{bench['oos_end']} AL {bench['always_long']['net']:+.2f} "
                  f"AS {bench['always_short']['net']:+.2f} FLAT {bench['always_flat']['net']:+.2f}")
        for cell in payload["cells"]:
            print(f"{cell['arm']:>6} {cell['window']:>14} seed {cell['seed']:>6}: net {cell['net']:+10.2f} gross {cell['gross']:+10.2f} tx {cell['turnover']:.0f}")
        for key, row in payload["dsr"].items():
            print(f"DSR {key}: mediana_net {row['median_net']:+.2f} ({row['seeds_net_positive']}/{row['seeds_total']} seedów >0) "
                  f"sharpe {row['sharpe_median_seed']:+.4f} PSR {row['psr_median_seed']:.3f} DSR {row['dsr_median_seed']:.3f}")
    elif args.command == "improve":
        seeds = tuple(int(s) for s in args.seeds.split(","))
        targets = tuple(args.targets.split(","))
        payload = run_improve(targets, seeds, args.workers, Path(args.out))
        for target, info in payload["targets"].items():
            for fold, bench in info["benchmarks"].items():
                print(f"[{target}/{fold}] test {bench['test_start']}..{bench['test_end']} AL {bench['always_long']['net']:+.2f} "
                      f"volAL-bin {bench['vol_al_binary_costed']['net']:+.2f} volAL-1/vol {bench['vol_al_continuous_costed']['net']:+.2f}")
        for key, choice in payload["lambda_choice"].items():
            print(f"lambda {key}: {choice['chosen']} (walidacja: {choice['validation_medians']})")
        for cell in payload["cells"]:
            print(f"{cell['target']} {cell['fold']} {cell['arm']:>18} seed {cell['seed']:>5}: net {cell['net']:+10.2f} "
                  f"(val {cell['validation_net']:+9.2f}) tx {cell['turnover']:7.1f} maxDD {cell['max_drawdown']:+9.2f}")


if __name__ == "__main__":
    cli()
