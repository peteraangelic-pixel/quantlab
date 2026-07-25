"""Ocena forward-testu: czy bot na zywo zachowuje sie jak w backtescie.

Po co: caly dorobek wokol Smart_Trade to backtesty — realne (replay tikowy
odchylka 0.0000), ale strojone z historia przed oczami. Jedyna dana, ktorej
NIE MAMY, to zachowanie do przodu. Ten modul zamienia log nadzorcy
(`QuantlabRiskSupervisor.cs` -> CSV) w werdykt wg kryteriow ustalonych PRZED
startem, zeby decyzja nie zapadala przez patrzenie na krzywa equity.

Kryteria (domyslne, do nadpisania w wywolaniu):
  1. trafialnosc krocząca >= progu oplacalnosci geometrii (83.7% dla P_D) —
     ponizej progu geometria przestaje sie oplacac NIEZALEZNIE od tego, jak
     ladnie wyglada saldo;
  2. ekspozycja kierunkowa <= 140% equity — granica zmierzona na wlasnych
     backtestach (zwyciezcy <= 135.6%, przegrani 166% i 398%);
  3. R na transakcje nie gorsze niz dolny kwantyl rozkladu backtestowego —
     test "czy to jeszcze ten sam bot", a nie "czy zarabia";
  4. minimalna liczba transakcji, zanim cokolwiek orzekamy.

Punkt 3 jest wazniejszy, niz wyglada: bot moze zarabiac na zywo i JEDNOCZESNIE
odstawac od swojego rozkladu (np. przez inne fille), co znaczy, ze backtest
przestal byc jego modelem — i przestaje byc podstawa do zwiekszania stawek.

CLI:
    python -m quantlab_research.forward_monitor <log.csv> [--events <events.json>]
        [--sl 292.35] [--min-trades 30]
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

#: Prog oplacalnosci geometrii P_D: przy SL 292.35 i typowym zysku ~56/oz
#: strategia wychodzi na zero przy ~83.7% trafien.
BREAK_EVEN_WR = 0.837
#: Granica ekspozycji kierunkowej (% equity) zmierzona na backtestach.
MAX_DIRECTIONAL_EXPOSURE_PCT = 140.0


@dataclass(frozen=True)
class Criteria:
    """Kryteria ustalane PRZED startem forward-testu."""

    min_trades: int = 30
    break_even_wr: float = BREAK_EVEN_WR
    max_exposure_pct: float = MAX_DIRECTIONAL_EXPOSURE_PCT
    #: Kwantyl rozkladu backtestowego, ponizej ktorego uznajemy odstepstwo.
    r_quantile: float = 0.10


def load_log(path: str) -> pd.DataFrame:
    """Log nadzorcy (CSV) -> ramka z kolumnami uzytymi w ocenie."""
    df = pd.read_csv(path)
    need = {"close_time_utc", "net_profit", "entry", "exit", "side"}
    missing = need - set(df.columns)
    if missing:
        raise ValueError(f"log nie ma kolumn: {sorted(missing)}")
    df["close_time_utc"] = pd.to_datetime(df["close_time_utc"], utc=True)
    return df.sort_values("close_time_utc").reset_index(drop=True)


def r_series(df: pd.DataFrame, sl_abs: float) -> np.ndarray:
    """R kazdej transakcji = ruch ceny na korzysc / dystans stopa.

    Liczymy z CEN, nie z zysku w walucie: zysk zalezy od wolumenu, a R ma byc
    porownywalne z backtestem niezaleznie od sizingu.
    """
    side = np.where(df["side"].astype(str).str.lower().str.startswith("b"), 1.0, -1.0)
    return (df["exit"].to_numpy() - df["entry"].to_numpy()) * side / sl_abs


def backtest_r(events_path: str, sl_abs: float) -> np.ndarray:
    """Rozklad R z backtestu bota (events.json cTradera)."""
    ev = json.load(open(events_path, encoding="utf-8"))
    by: dict = {}
    for e in ev:
        by.setdefault(e["positionId"], []).append(e)
    out = []
    for evs in by.values():
        evs.sort(key=lambda x: x["serial"])
        op = next((x for x in evs if x.get("entryPrice") and "Utw" in x["event"]), None)
        cl = next((x for x in evs if x.get("closePrice") is not None), None)
        if not op or not cl:
            continue
        side = 1 if op["type"] == "Buy" else -1
        out.append((cl["closePrice"] - op["entryPrice"]) * side / sl_abs)
    return np.array(out, dtype=float)


def rolling_win_rate(r: np.ndarray, window: int) -> float:
    """Trafialnosc na ostatnich `window` transakcjach (nan przy zbyt malej probie)."""
    if len(r) < window:
        return float("nan")
    return float((r[-window:] > 0).mean())


def evaluate(
    live: pd.DataFrame,
    sl_abs: float,
    bt_r: np.ndarray | None = None,
    crit: Criteria = Criteria(),
) -> dict:
    """Werdykt forward-testu wg kryteriow z `crit`."""
    r = r_series(live, sl_abs)
    n = len(r)
    res: dict = {
        "n_transakcji": int(n),
        "sumaR": float(r.sum()) if n else 0.0,
        "R_na_trx": float(r.mean()) if n else 0.0,
        "trafialnosc": float((r > 0).mean()) if n else 0.0,
        "trafialnosc_krocząca": rolling_win_rate(r, crit.min_trades),
        "kryteria": {
            "min_trades": crit.min_trades,
            "break_even_wr": crit.break_even_wr,
            "max_exposure_pct": crit.max_exposure_pct,
            "r_quantile": crit.r_quantile,
        },
    }
    if "directional_exposure_pct" in live.columns and n:
        exp = live["directional_exposure_pct"].to_numpy(dtype=float)
        res["ekspozycja_max_pct"] = float(np.nanmax(exp))
        res["ekspozycja_p95_pct"] = float(np.nanpercentile(exp, 95))
    if bt_r is not None and len(bt_r) > 2:
        prog = float(np.quantile(bt_r, crit.r_quantile))
        res["backtest_R_na_trx"] = float(bt_r.mean())
        res["backtest_prog_kwantyl"] = prog
        res["odstepstwo_od_backtestu"] = bool(n and float(r.mean()) < prog)

    naruszenia = []
    if n < crit.min_trades:
        naruszenia.append(f"za malo transakcji ({n} < {crit.min_trades}) — brak werdyktu")
    else:
        wr = res["trafialnosc_krocząca"]
        if not math.isnan(wr) and wr < crit.break_even_wr:
            naruszenia.append(
                f"trafianlosc krocząca {wr:.1%} < prog oplacalnosci {crit.break_even_wr:.1%}"
            )
        if res.get("ekspozycja_max_pct", 0.0) > crit.max_exposure_pct:
            naruszenia.append(
                f"ekspozycja kierunkowa {res['ekspozycja_max_pct']:.0f}% "
                f"> granica {crit.max_exposure_pct:.0f}%"
            )
        if res.get("odstepstwo_od_backtestu"):
            naruszenia.append(
                f"R/trx {res['R_na_trx']:+.3f} ponizej kwantyla {crit.r_quantile:.0%} "
                f"rozkladu backtestowego ({res['backtest_prog_kwantyl']:+.3f}) — "
                "backtest przestal byc modelem tego bota"
            )
    res["naruszenia"] = naruszenia
    res["werdykt"] = (
        "ZA WCZESNIE" if n < crit.min_trades
        else "ZGODNY Z BACKTESTEM" if not naruszenia
        else "ODSTEPSTWO — patrz naruszenia"
    )
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("log_csv")
    ap.add_argument("--events", default="", help="events.json backtestu do porownania")
    ap.add_argument("--sl", type=float, default=292.35, help="dystans stopa (jednostki ceny)")
    ap.add_argument("--min-trades", type=int, default=30)
    a = ap.parse_args(argv)

    live = load_log(a.log_csv)
    bt = backtest_r(a.events, a.sl) if a.events else None
    res = evaluate(live, a.sl, bt, Criteria(min_trades=a.min_trades))
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["werdykt"] != "ODSTEPSTWO — patrz naruszenia" else 2


if __name__ == "__main__":
    raise SystemExit(main())
