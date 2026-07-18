"""System nagród (RL-owa selekcja): konkurujący agenci nagradzani za zysk.

Pomysł użytkownika (2026-07-18): populacja agentów, nagroda = net PnL,
najlepsi przechodzą dalej i mutują — czy „trening przez nagrody" wyłania
agentów lepszych niż przypadek?

Hipoteza (ex ante, zapisana przed uruchomieniem):
1. krzywa nagrody na TRENINGU rośnie z pokoleniami (to pewnik — selekcja
   maksymalizuje to, co mierzy);
2. na OOS wyewoluowany czempion NIE zarabia po kosztach i NIE jest lepszy
   od czempiona ślepego losowego szukania z TYM SAMYM budżetem ewaluacji;
3. na danych syntetycznych BEZ sygnału (przetasowane przyrosty mid —
   niszczy autokorelację, zachowuje rozkład i spread) ewolucja „poprawia"
   trening porównywalnie do danych realnych — czyli mechanizm nagród
   uczy się szumu, nie rynku.

Werdykt DECISIONS.md („AI-trener", „best-of-N") przewiduje 2 i 3; ten
eksperyment testuje to wprost w formie systemu nagród.

Uruchom (z korzenia repo):
    python -m quantlab_research.reward_training data/ticks XAUUSD
"""

from __future__ import annotations

import json
import sys

import numpy as np

from quantlab_research.backtest import SPECS, ExecParams, run
from quantlab_research.strategies import trend_follower
from quantlab_research.ticks import load_ticks

POP = 40
GENERATIONS = 12
SURVIVORS = 10
SEED = 42
TRAIN_FRAC = 0.6
EMBARGO_MS = 3_600_000  # 1 h > max_hold każdej strategii

PARAM_BOUNDS = {
    "lookback_ms": (1_000.0, 120_000.0),
    "enter_bp": (1.0, 30.0),
    "trail_bp": (1.0, 30.0),
    "max_hold_ms": (10_000.0, 1_800_000.0),
    "cooldown_ms": (0.0, 60_000.0),
}


def random_params(rng: np.random.Generator) -> dict:
    p = {"lots": 1.0}
    for k, (lo, hi) in PARAM_BOUNDS.items():
        if k == "cooldown_ms":
            p[k] = float(rng.uniform(lo, hi))
        else:
            p[k] = float(10 ** rng.uniform(np.log10(lo), np.log10(hi)))
    p["lookback_ms"] = int(p["lookback_ms"])
    p["max_hold_ms"] = int(p["max_hold_ms"])
    p["cooldown_ms"] = int(p["cooldown_ms"])
    return p


def mutate(rng: np.random.Generator, parent: dict, sigma: float = 0.3) -> dict:
    """Potomek: log-normalny szum na każdej osi, przycięty do granic."""
    child = {"lots": 1.0}
    for k, (lo, hi) in PARAM_BOUNDS.items():
        base = max(float(parent[k]), lo if lo > 0 else 1.0)
        v = base * float(np.exp(rng.normal(0.0, sigma)))
        v = float(np.clip(v, lo, hi))
        child[k] = int(v) if k.endswith("_ms") else v
    return child


# Współdzielone przez workery (wzorzec arena.py/run_stage2_verdict.py).
_TICKS: list[dict] = []
_SYMBOL = ""


def _init_worker(ticks: list[dict], symbol: str) -> None:
    global _TICKS, _SYMBOL
    _TICKS, _SYMBOL = ticks, symbol


def _reward(params: dict) -> float:
    r = run(_TICKS, trend_follower(**params), SPECS[_SYMBOL], ExecParams(), record=False)
    return float(r.summary["net_pnl"])


def eval_population(pool, population: list[dict]) -> np.ndarray:
    return np.array(pool.map(_reward, population))


def evolve(pool, rng: np.random.Generator, label: str) -> dict:
    """Pełny bieg ewolucji na tickach workerów; zwraca historię i czempiona."""
    population = [random_params(rng) for _ in range(POP)]
    best_curve, median_curve = [], []
    best_params, best_reward = None, -np.inf
    for gen in range(GENERATIONS):
        rewards = eval_population(pool, population)
        order = np.argsort(rewards)[::-1]
        best_curve.append(float(rewards[order[0]]))
        median_curve.append(float(np.median(rewards)))
        if rewards[order[0]] > best_reward:
            best_reward = float(rewards[order[0]])
            best_params = population[order[0]]
        survivors = [population[i] for i in order[:SURVIVORS]]
        children = [
            mutate(rng, survivors[int(rng.integers(SURVIVORS))])
            for _ in range(POP - SURVIVORS)
        ]
        population = survivors + children
        print(f"  [{label}] pokolenie {gen + 1}/{GENERATIONS}: "
              f"best {best_curve[-1]:+.2f}, mediana {median_curve[-1]:+.2f}")
    return {
        "best_curve": best_curve,
        "median_curve": median_curve,
        "champion": best_params,
        "champion_train": best_reward,
    }


def shuffle_mid_path(ticks: list[dict], rng: np.random.Generator) -> list[dict]:
    """Syntetyczny bezsygnałowy bliźniak: przetasowane przyrosty mid,
    oryginalne spready i znaczniki czasu."""
    mids = np.array([(t["bid"] + t["ask"]) / 2.0 for t in ticks])
    spreads = np.array([t["ask"] - t["bid"] for t in ticks])
    inc = np.diff(mids)
    rng.shuffle(inc)
    path = np.concatenate([[mids[0]], mids[0] + np.cumsum(inc)])
    # Dolna kotwica: nie dopuszczamy cen <= 0 (przy złocie nierealne i tak).
    path = np.maximum(path, spreads.max() * 2)
    out = []
    for t, m, s in zip(ticks, path, spreads):
        out.append({**t, "bid": float(m - s / 2.0), "ask": float(m + s / 2.0)})
    return out


def improvement(curve: list[float]) -> float:
    """Przyrost nagrody best-of-gen od startu do końca (USD)."""
    return curve[-1] - curve[0]


def main(argv: list[str] | None = None) -> int:
    import multiprocessing

    args = argv if argv is not None else sys.argv[1:]
    data_dir = args[0] if args else "data/ticks"
    symbol = args[1] if len(args) > 1 else "XAUUSD"

    import polars as pl

    df = load_ticks(data_dir).filter(pl.col("symbol") == symbol)
    ticks = [t for t in df.iter_rows(named=True)
             if t["bid"] is not None and t["ask"] is not None]
    t0, t1 = ticks[0]["recv_ts_ms"], ticks[-1]["recv_ts_ms"]
    split_ts = t0 + int((t1 - t0) * TRAIN_FRAC)
    train = [t for t in ticks if t["recv_ts_ms"] < split_ts]
    oos = [t for t in ticks if t["recv_ts_ms"] >= split_ts + EMBARGO_MS]
    print(f"{symbol}: trening {len(train)} ticków, OOS {len(oos)} ticków "
          f"(embargo {EMBARGO_MS // 60_000} min)")

    rng = np.random.default_rng(SEED)
    ctx = multiprocessing.get_context("spawn")

    # 1. Ewolucja nagradzana zyskiem na REALNYM treningu.
    with ctx.Pool(initializer=_init_worker, initargs=(train, symbol)) as pool:
        real = evolve(pool, np.random.default_rng(SEED), "real")
        # 2. Kontrola: ślepe losowe szukanie z TYM SAMYM budżetem ewaluacji.
        budget = POP * GENERATIONS
        randoms = [random_params(rng) for _ in range(budget)]
        rand_rewards = eval_population(pool, randoms)
        rand_champion = randoms[int(np.argmax(rand_rewards))]
        rand_train = float(rand_rewards.max())
        print(f"  [random-search] najlepszy z {budget}: {rand_train:+.2f}")

    # 3. Kontrola negatywna: ewolucja na szumie bez sygnału.
    synth = shuffle_mid_path(train, np.random.default_rng(SEED + 1))
    with ctx.Pool(initializer=_init_worker, initargs=(synth, symbol)) as pool:
        noise = evolve(pool, np.random.default_rng(SEED), "szum")

    # Werdykt: czempioni na OOS (nagroda liczona identycznie, dane przyszłe).
    with ctx.Pool(initializer=_init_worker, initargs=(oos, symbol)) as pool:
        oos_evolved, oos_random = pool.map(_reward, [real["champion"], rand_champion])
    print(f"OOS: czempion ewolucji {oos_evolved:+.2f}, "
          f"czempion losowego szukania {oos_random:+.2f}")

    learned_market = oos_evolved > 0.0 and oos_evolved > oos_random
    noise_ratio = (
        improvement(noise["best_curve"]) / improvement(real["best_curve"])
        if improvement(real["best_curve"]) > 0
        else float("nan")
    )
    verdict = (
        "SYGNAL: ewolucja nagrodami wylonila agenta zyskownego OOS i lepszego od "
        "slepego szukania — wymaga replikacji zanim uznamy"
        if learned_market
        else "BRAK sygnalu: system nagrod maksymalizuje trening, ale OOS nie zarabia "
        "po kosztach / nie bije slepego losowego szukania; poprawa na szumie "
        f"(ratio {noise_ratio:.2f}) pokazuje, ze mechanizm rowna sie zapamietywanie"
    )
    line = {
        "kind": "reward_training_verdict",
        "symbol": symbol,
        "train_ticks": len(train),
        "oos_ticks": len(oos),
        "pop": POP,
        "generations": GENERATIONS,
        "budget_evals": POP * GENERATIONS,
        "seed": SEED,
        "train_best_curve": [round(x, 2) for x in real["best_curve"]],
        "train_improvement": round(improvement(real["best_curve"]), 2),
        "noise_best_curve": [round(x, 2) for x in noise["best_curve"]],
        "noise_improvement": round(improvement(noise["best_curve"]), 2),
        "noise_vs_real_improvement_ratio": round(noise_ratio, 3)
        if noise_ratio == noise_ratio
        else None,
        "champion_train": round(real["champion_train"], 2),
        "random_search_train": round(rand_train, 2),
        "oos_evolved": round(oos_evolved, 2),
        "oos_random_search": round(oos_random, 2),
        "champion_params": real["champion"],
        "verdict": verdict,
    }
    print(json.dumps(line, ensure_ascii=False, indent=2))
    print("\n--- linia do research/experiments.jsonl ---")
    print(json.dumps(line, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
