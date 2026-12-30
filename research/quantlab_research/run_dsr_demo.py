"""Demo Deflated Sharpe: dlaczego best-of-N to loteria (Etap 5).

Odbija eksperymenty projektu (najlepszy z 5000 vs 150k agentów): generuje N
strategii CZYSTEGO szumu, bierze najlepszą po Sharpe, i pokazuje, że jej
surowy Sharpe rośnie z N (statystyka ekstremów), a Deflated Sharpe — który
uwzględnia liczbę prób — pozostaje nieprzekonujący. To ilościowa forma
lekcji „ranking areny nie niesie informacji".

Uruchom: python -m quantlab_research.run_dsr_demo
"""

from __future__ import annotations

import numpy as np

from quantlab_research.deflated_sharpe import (
    deflated_sharpe_ratio,
    expected_max_sharpe,
    sharpe_ratio,
)


def demo(t: int = 250, seed: int = 0) -> list[dict]:
    """Dla kilku N: najlepszy z N szumów — surowy Sharpe vs SR* vs DSR."""
    rng = np.random.default_rng(seed)
    rows = []
    for n in (100, 5_000, 150_000):
        mat = rng.standard_normal((t, n)) * 0.01
        sharpes = np.array([sharpe_ratio(mat[:, j]) for j in range(n)])
        j_best = int(np.argmax(sharpes))
        best = mat[:, j_best]
        var_trials = float(sharpes.var(ddof=1))
        sr_star = expected_max_sharpe(n, var_trials)
        dsr = deflated_sharpe_ratio(
            best, n_trials=n, variance_trials=var_trials, observed_sr=sharpes[j_best]
        )
        rows.append(
            {
                "n_trials": n,
                "best_raw_sharpe": round(float(sharpes[j_best]), 4),
                "sr_star": round(sr_star, 4),
                "deflated_sharpe": round(dsr, 4),
            }
        )
    return rows


def main() -> int:
    rows = demo()
    print(f"{'N prób':>10} {'surowy Sharpe':>14} {'próg SR*':>10} {'DSR':>8}")
    for r in rows:
        print(
            f"{r['n_trials']:>10} {r['best_raw_sharpe']:>14.4f} "
            f"{r['sr_star']:>10.4f} {r['deflated_sharpe']:>8.4f}"
        )
    print(
        "\nSurowy Sharpe najlepszego ROŚNIE z N (statystyka ekstremów), ale próg\n"
        "SR* rośnie razem z nim — DSR pozostaje niski: to szum, nie przewaga."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
