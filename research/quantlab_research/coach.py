"""Eksperyment "trener + DSR" (offline; test hipotezy usera 2026-07-16).

Hipoteza: agenci (trend_follower) są "sztywni"; obserwator, który widzi ich
błędy (za wczesne wyjście, przetrzymanie, przepłacanie kosztów) i iteracyjnie
poprawia parametry, wydobędzie lepsze wyniki.

Uczciwy test: trener widzi WYŁĄCZNIE okno in-sample; po K rundach poprawek
strojoną populację ocenia się na out-of-sample. Kontrole: (a) RandomCoach —
zmiany o tej samej skali, ale bez kierunku (czy pomaga "mądrość" trenera,
czy samo ruszanie parametrami?); (b) brak trenera. Sędzia: Sharpe OOS +
Deflated Sharpe z licznikiem prób N = populacja × (rundy+1) — trener
efektywnie przeszukuje tyle konfiguracji, więc tyle musi "odpokutować".

Trenerem może być heurystyka (deterministyczna, zawsze dostępna) albo
lokalny LLM przez endpoint OpenAI-compatible (LM Studio/Ollama) — interfejs
Coach jest wstrzykiwalny. LLM NIGDY nie jest w pętli decyzji handlowej:
działa offline, na diagnostykach, a jego produkt przechodzi ten sam
walk-forward co wszystko inne (DECISIONS.md).
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass, replace
from typing import Callable, Protocol

import numpy as np

from quantlab_research.backtest import ExecParams, InstrumentSpec, Result, run
from quantlab_research.deflated_sharpe import deflated_sharpe_ratio, sharpe_ratio
from quantlab_research.strategies import trend_follower

DAY_MS = 86_400_000


@dataclass(frozen=True)
class TrendParams:
    """Osobowość trend_followera (osie: odwaga wejścia / cierpliwość)."""

    lookback_ms: int
    enter_bp: float
    trail_bp: float
    max_hold_ms: int
    cooldown_ms: int

    def clamped(self, lo_bp: float = 0.5, hi_bp: float = 500.0) -> "TrendParams":
        """Trzyma parametry w sensownych granicach (bp i czasy)."""
        return TrendParams(
            lookback_ms=int(min(max(self.lookback_ms, 3_600_000), 30 * DAY_MS)),
            enter_bp=min(max(self.enter_bp, lo_bp), hi_bp),
            trail_bp=min(max(self.trail_bp, lo_bp), hi_bp),
            max_hold_ms=int(min(max(self.max_hold_ms, 3_600_000), 90 * DAY_MS)),
            cooldown_ms=int(min(max(self.cooldown_ms, 0), 30 * DAY_MS)),
        )

    def scaled(self, mults: dict[str, float]) -> "TrendParams":
        """Nowe parametry = stare × mnożniki (klucze jak pola; brak = 1.0)."""
        return TrendParams(
            lookback_ms=int(self.lookback_ms * mults.get("lookback_ms", 1.0)),
            enter_bp=self.enter_bp * mults.get("enter_bp", 1.0),
            trail_bp=self.trail_bp * mults.get("trail_bp", 1.0),
            max_hold_ms=int(self.max_hold_ms * mults.get("max_hold_ms", 1.0)),
            cooldown_ms=int(self.cooldown_ms * mults.get("cooldown_ms", 1.0)),
        ).clamped()


def random_population(n: int, seed: int = 0) -> list[TrendParams]:
    """Losowa populacja startowa w skali barów H1 (lookback godziny-dni)."""
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        out.append(
            TrendParams(
                lookback_ms=rng.randint(6, 24 * 7) * 3_600_000,
                enter_bp=rng.uniform(5.0, 80.0),
                trail_bp=rng.uniform(5.0, 80.0),
                max_hold_ms=rng.randint(4, 24 * 20) * 3_600_000,
                cooldown_ms=rng.randint(0, 48) * 3_600_000,
            ).clamped()
        )
    return out


def make_strategy(p: TrendParams):
    return trend_follower(
        lots=1.0,
        lookback_ms=p.lookback_ms,
        enter_bp=p.enter_bp,
        trail_bp=p.trail_bp,
        max_hold_ms=p.max_hold_ms,
        cooldown_ms=p.cooldown_ms,
    )


# ----------------------------- diagnostyka ---------------------------------


def diagnose(
    result: Result,
    mid_ts: np.ndarray,
    mid_px: np.ndarray,
    params: TrendParams,
    post_exit_horizon_ms: int | None = None,
) -> dict:
    """Diagnostyka "błędów" agenta z wypełnień — to, co widziałby trener.

    - early_exit_frac: po jakim ułamku wyjść cena poszła DALEJ w stronę
      pozycji o >= trail_bp w horyzoncie post-exit (czyli "za wcześnie wyszedł").
    - timeout_exit_frac: ułamek wyjść z limitu czasu (hold >= max_hold).
    - cost_share: (prowizja+spread) / |gross| — ile zjadają koszty.
    Wymaga record=True (fills). mid_ts/mid_px = oś czasu i mid do wyceny
    po wyjściu (searchsorted)."""
    horizon = post_exit_horizon_ms or params.max_hold_ms
    fills = result.fills
    s = result.summary
    trades = []
    entry = None  # trend_follower zawsze chodzi 0 -> ±lots -> 0
    for row in fills.iter_rows(named=True):
        if entry is None:
            entry = row
        else:
            trades.append((entry, row))
            entry = None
    n = len(trades)
    if n == 0:
        return {
            "n_trades": 0,
            "win_rate": float("nan"),
            "early_exit_frac": 0.0,
            "timeout_exit_frac": 0.0,
            "cost_share": 0.0,
            "avg_hold_ms": 0.0,
        }
    wins = 0
    early = 0
    timeouts = 0
    hold_total = 0
    for e, x in trades:
        direction = 1.0 if e["lots"] > 0 else -1.0
        pnl = direction * (x["price"] - e["price"])
        if pnl > 0:
            wins += 1
        hold = x["ts_ms"] - e["ts_ms"]
        hold_total += hold
        if hold >= params.max_hold_ms:
            timeouts += 1
        # Czy po wyjściu cena kontynuowała w stronę pozycji o >= trail_bp?
        j = int(np.searchsorted(mid_ts, x["ts_ms"] + horizon, side="left"))
        if j < len(mid_px):
            move_bp = direction * (mid_px[j] - x["price"]) / x["price"] * 1e4
            if move_bp >= params.trail_bp:
                early += 1
    gross = abs(s.get("gross_pnl", 0.0))
    costs = s.get("commission", 0.0) + s.get("spread_cost", 0.0)
    return {
        "n_trades": n,
        "win_rate": wins / n,
        "early_exit_frac": early / n,
        "timeout_exit_frac": timeouts / n,
        "cost_share": costs / gross if gross > 0 else 1.0,
        "avg_hold_ms": hold_total / n,
    }


# ------------------------------- trenerzy ----------------------------------


class Coach(Protocol):
    def propose(self, params: TrendParams, diag: dict) -> TrendParams: ...


class HeuristicCoach:
    """Deterministyczny "trener-rozsądek": reaguje na diagnozy dokładnie tak,
    jak w hipotezie usera (za wcześnie wychodzi -> wydłuż cierpliwość, koszty
    zjadają -> wybredniejsze wejścia, itd.)."""

    def propose(self, params: TrendParams, diag: dict) -> TrendParams:
        m: dict[str, float] = {}
        if diag["n_trades"] == 0:
            m["enter_bp"] = 0.7  # nie handluje wcale -> poluzuj próg
            return params.scaled(m)
        if diag["early_exit_frac"] > 0.35:
            m["trail_bp"] = 1.3  # za wcześnie ucieka -> więcej cierpliwości
        if diag["timeout_exit_frac"] > 0.5 and diag["win_rate"] < 0.5:
            m["max_hold_ms"] = 0.7  # przetrzymuje stratne -> tnij szybciej
        elif diag["timeout_exit_frac"] > 0.5:
            m["max_hold_ms"] = 1.3  # timeout ucina zyskowne -> trzymaj dłużej
        add_cooldown = False
        if diag["cost_share"] > 0.6:
            m["enter_bp"] = m.get("enter_bp", 1.0) * 1.25  # przepłaca -> wybredniej
            m["cooldown_ms"] = 1.5
            add_cooldown = True
        if diag["win_rate"] < 0.35:
            m["enter_bp"] = m.get("enter_bp", 1.0) * 1.15
        out = params.scaled(m) if m else params
        if add_cooldown and out.cooldown_ms < 6 * 3_600_000:
            # mnożenie zera nic nie daje — wprowadź minimalną pauzę 6 h
            out = replace(out, cooldown_ms=6 * 3_600_000)
        return out


class RandomCoach:
    """Kontrola: zmiany o tej samej skali co HeuristicCoach, ale bez kierunku.
    Jeśli "mądry" trener nie bije losowego, jego mądrość nie wnosi informacji."""

    FIELDS = ("enter_bp", "trail_bp", "max_hold_ms", "cooldown_ms")

    def __init__(self, seed: int = 0, sigma: float = 0.25):
        self.rng = random.Random(seed)
        self.sigma = sigma

    def propose(self, params: TrendParams, diag: dict) -> TrendParams:
        m = {f: math.exp(self.rng.gauss(0.0, self.sigma)) for f in self.FIELDS}
        return params.scaled(m)


class NullCoach:
    """Kontrola: brak poprawek."""

    def propose(self, params: TrendParams, diag: dict) -> TrendParams:
        return params


LLM_PROMPT_TEMPLATE = """Jesteś trenerem agenta trend-following. Agent ma parametry:
{params}
Diagnostyka jego transakcji na oknie treningowym:
{diag}
Objaśnienia: early_exit_frac = ułamek wyjść, po których cena kontynuowała
w stronę pozycji (wyszedł za wcześnie); timeout_exit_frac = ułamek wyjść z
limitu czasu; cost_share = ile zysku brutto zjadają koszty.
Zaproponuj MNOŻNIKI korekt parametrów (0.5-2.0). Odpowiedz WYŁĄCZNIE JSON:
{{"enter_bp": 1.0, "trail_bp": 1.0, "max_hold_ms": 1.0, "cooldown_ms": 1.0}}"""


class LLMCoach:
    """Trener-LLM przez endpoint OpenAI-compatible (LM Studio/Ollama/llama.cpp).

    `client(prompt) -> str` jest wstrzykiwalny (testy podają atrapę). Produkcja:
    client=openai_compat_client(base_url, model). Zła odpowiedź (nie-JSON,
    wartości poza [0.5, 2.0] są przycinane; brak klucza = 1.0) nie wysadza
    eksperymentu — wtedy parametry zostają bez zmian."""

    def __init__(self, client: Callable[[str], str]):
        self.client = client

    def propose(self, params: TrendParams, diag: dict) -> TrendParams:
        prompt = LLM_PROMPT_TEMPLATE.format(
            params=json.dumps(params.__dict__, ensure_ascii=False),
            diag=json.dumps(
                {k: (round(v, 4) if isinstance(v, float) else v) for k, v in diag.items()},
                ensure_ascii=False,
            ),
        )
        try:
            raw = self.client(prompt)
            start, end = raw.find("{"), raw.rfind("}")
            data = json.loads(raw[start : end + 1])
            m = {
                f: min(max(float(data.get(f, 1.0)), 0.5), 2.0)
                for f in ("enter_bp", "trail_bp", "max_hold_ms", "cooldown_ms")
            }
            return params.scaled(m)
        except Exception:
            return params


def openai_compat_client(
    base_url: str = "http://localhost:1234/v1",
    model: str = "local",
    timeout: float = 120.0,
) -> Callable[[str], str]:
    """Minimalny klient chat-completions (stdlib) do lokalnych serwerów
    (LM Studio domyślnie nasłuchuje na :1234). Bez zależności zewnętrznych."""
    import urllib.request

    def client(prompt: str) -> str:
        payload = json.dumps(
            {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            out = json.loads(resp.read().decode("utf-8"))
        return out["choices"][0]["message"]["content"]

    return client


# ------------------------------ eksperyment --------------------------------


def _daily_returns(result: Result) -> np.ndarray:
    """Dzienna zmiana equity (USD) z krzywej equity (record=True)."""
    eq = result.equity
    if len(eq) == 0:
        return np.zeros(0)
    days = (eq["ts_ms"] // DAY_MS).to_numpy()
    vals = eq["equity"].to_numpy()
    # Ostatnia wycena każdego dnia: unique na odwróconej osi daje indeksy
    # PIERWSZYCH wystąpień w odwróconym = OSTATNICH w oryginale; unikalne dni
    # wychodzą posortowane rosnąco, więc kolejność jest już właściwa.
    _, idx_rev = np.unique(days[::-1], return_index=True)
    daily = vals[len(vals) - 1 - idx_rev]
    return np.diff(daily, prepend=0.0)


@dataclass
class CoachRunResult:
    coach_name: str
    oos_daily: np.ndarray  # spula dziennych zwrotów OOS (średnia populacji)
    oos_sharpe: float
    oos_pnl_total: float
    dsr: float
    mean_is_sharpe_final: float


def run_coaching_experiment(
    ticks: list[dict],
    spec: InstrumentSpec,
    coaches: dict[str, Coach],
    population: int = 24,
    rounds: int = 3,
    is_window_ms: int = 2 * 365 * DAY_MS,
    oos_window_ms: int = 180 * DAY_MS,
    step_ms: int | None = None,
    seed: int = 0,
    exec_params: ExecParams = ExecParams(),
) -> dict[str, CoachRunResult]:
    """Walk-forward: w każdym foldzie trener stroi populację przez `rounds`
    rund NA IS, po czym strojona populacja jest oceniana na OOS. Zwraca wynik
    per trener (spula dziennych zwrotów OOS = średnia po populacji).

    DSR liczony z licznikiem prób N = population × (rounds+1) — tyle
    konfiguracji trener efektywnie obejrzał."""
    step_ms = step_ms or oos_window_ms
    ts_all = np.array([t["recv_ts_ms"] for t in ticks], dtype=np.int64)
    mid_all = np.array(
        [(t["bid"] + t["ask"]) / 2.0 for t in ticks], dtype=np.float64
    )
    t0, t1 = int(ts_all[0]), int(ts_all[-1])

    folds = []
    start = t0
    while start + is_window_ms + oos_window_ms <= t1:
        folds.append((start, start + is_window_ms, start + is_window_ms + oos_window_ms))
        start += step_ms
    if not folds:
        raise ValueError("za krótka historia na choćby jeden fold")

    def slice_ticks(lo: int, hi: int) -> list[dict]:
        i = int(np.searchsorted(ts_all, lo, side="left"))
        j = int(np.searchsorted(ts_all, hi, side="left"))
        return ticks[i:j]

    init_pop = random_population(population, seed=seed)
    results: dict[str, CoachRunResult] = {}

    for name, coach in coaches.items():
        oos_daily_folds: list[np.ndarray] = []
        oos_pnl = 0.0
        is_sharpes_final: list[float] = []
        for f_idx, (lo, mid_t, hi) in enumerate(folds):
            is_ticks = slice_ticks(lo, mid_t)
            oos_ticks = slice_ticks(mid_t, hi)
            is_i = int(np.searchsorted(ts_all, lo, side="left"))
            is_j = int(np.searchsorted(ts_all, mid_t, side="left"))
            m_ts, m_px = ts_all[is_i:is_j], mid_all[is_i:is_j]

            pop = list(init_pop)
            for _ in range(rounds):
                new_pop = []
                for p in pop:
                    res = run(iter(is_ticks), make_strategy(p), spec, exec_params)
                    diag = diagnose(res, m_ts, m_px, p)
                    new_pop.append(coach.propose(p, diag))
                pop = new_pop

            # Ocena OOS strojonej populacji: równa waga, dzień po dniu.
            per_agent_daily = []
            for p in pop:
                res_is = run(
                    iter(is_ticks), make_strategy(p), spec, exec_params
                )
                is_sharpes_final.append(
                    sharpe_ratio(_daily_returns(res_is))
                    if len(res_is.equity)
                    else 0.0
                )
                res = run(iter(oos_ticks), make_strategy(p), spec, exec_params)
                d = _daily_returns(res)
                per_agent_daily.append(d)
                oos_pnl += res.summary["net_pnl"]
            max_len = max(len(d) for d in per_agent_daily)
            stacked = np.zeros((len(per_agent_daily), max_len))
            for k, d in enumerate(per_agent_daily):
                stacked[k, : len(d)] = d
            oos_daily_folds.append(stacked.mean(axis=0))

        pooled = np.concatenate(oos_daily_folds)
        n_trials = population * (rounds + 1)
        finite = [s for s in is_sharpes_final if np.isfinite(s)]
        var_trials = float(np.var(finite, ddof=1)) if len(finite) > 1 else 0.0
        results[name] = CoachRunResult(
            coach_name=name,
            oos_daily=pooled,
            oos_sharpe=sharpe_ratio(pooled) if len(pooled) > 1 else 0.0,
            oos_pnl_total=oos_pnl,
            dsr=deflated_sharpe_ratio(pooled, n_trials, var_trials)
            if len(pooled) > 2
            else float("nan"),
            mean_is_sharpe_final=float(np.mean(finite)) if finite else 0.0,
        )
    return results
