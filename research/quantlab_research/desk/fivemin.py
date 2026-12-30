"""Symulator 5-min rynków UP/DOWN BTC — WYŁĄCZNIE paper (research).

Mechanika z researchu (docs/POSTY-ANALIZA-2026-12-30.md §2):
- okna 300 s, 288/dzień; UP płaci $1 gdy rozliczenie >= strike (REMIS → UP),
  brak raportu → $0.50 na obie strony;
- od 2026-08 rozliczenie = Chainlink Data Streams **TWAP 60 s**: strike =
  TWAP przy otwarciu okna, rozliczenie = TWAP ostatnich 60 s (TWAP
  spłaszcza końcówkę — ruch z ostatnich 5 s waży ~1/6);
- inwariant CLOB: 1 UP + 1 DOWN = $1 → kupno OBU stron kosztuje $1 + opłaty
  = NIE jest arbitrażem po kosztach (lekcja paper-week @ZJPG123);
- selekcja okien @ZJPG123: akcja ~2 min przed końcem, kupuj TANĄ stronę,
  nigdy poniżej 5¢, nigdy powyżej 70¢, pomiń okno bez przewagi
  (skip 7/10 okien odwraca fee-drag);
- Risk: 3 stratne dni z rzędu → pauza.

Uczciwie: to SYMULATOR. Cen CLOB nie znamy historycznie (brak replay) —
cena udziału jest HEURYSTYKĄ (normalna wokół TWAP, sigma z ostatnich
świec), służy do badania selekcji okien, nie do symulowania realnego PnL
rynku. ŻADNEJ egzekucji: Polymarket jako arena wykonawcza wykluczony
(user banned w PL), live = wyłącznie Etap 5 na wybranym przez usera
brokerze. `live=True` podnosi ValueError.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

PAPER_ONLY = True


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


@dataclass
class FiveMinConfig:
    window_s: int = 300
    twap_s: int = 60
    decision_offset_s: int = 120     # akcja ~2 min przed końcem
    min_price: float = 0.05          # ZJPG123: nigdy taniej niż 5¢
    max_price: float = 0.70          # ZJPG123: nigdy drożej niż 70¢
    edge_min: float = 0.02           # p_model - cena >= edge + opłata
    fee_rate: float = 0.02           # taker na notional
    risk_pause_days: int = 3         # 3 stratne dni z rzędu → pauza
    live: bool = False               # ZAWSZE False (paper only)


def _twap(bars: "list[dict]", t0: int, t1: int) -> "float | None":
    """Średnia close ze świec w [t0, t1); None gdy brak próbek."""
    samples = [float(b["close"]) for b in bars if t0 <= int(b["ts_ms"]) < t1]
    return sum(samples) / len(samples) if samples else None


def window_outcome(bars: "list[dict]", w_start: int, w_end: int,
                   twap_s: int = 60) -> dict:
    """UP/DOWN/void dla okna [w_start, w_end) (ts w ms). TWAP na obu końcach."""
    strike = _twap(bars, w_start - twap_s * 1000, w_start)
    settle = _twap(bars, w_end - twap_s * 1000, w_end)
    if strike is None or settle is None:
        return {"outcome": "void", "strike": None, "settle": None}
    outcome = "UP" if settle >= strike else "DOWN"  # remis → UP
    return {"outcome": outcome, "strike": strike, "settle": settle}


def model_price(dist: float, t_remaining_s: float, sigma: float) -> float:
    """Heurystyka ceny UP: P(TWAP_koniec >= TWAP_otwarcie).

    `dist` = bieżąca cena / strike - 1; im większa przewaga i mniej czasu,
    tym pewniejsza strona. To MODEL do researchu, nie ceny z CLOB.
    """
    sigma_eff = max(sigma * math.sqrt(max(t_remaining_s, 1.0) / 300.0), 1e-6)
    return min(0.99, max(0.01, _norm_cdf(dist / sigma_eff)))


def consecutive_losing_days(day_pnl: "dict[str, float]") -> int:
    """Liczba dzisiejszych Z RZĘDU stratnych dni (sterowanie pauzą)."""
    n = 0
    for d in sorted(day_pnl, reverse=True):
        if day_pnl[d] < 0:
            n += 1
        else:
            break
    return n


def simulate(bars, cfg: "FiveMinConfig | None" = None,
             out: "str | Path | None" = None) -> dict:
    """Paper-symulacja strategii okien 5-min. Deterministyczna.

    `bars` — list[dict] lub polars DataFrame ( Desk/generate_bars).
    """
    cfg = cfg or FiveMinConfig()
    if hasattr(bars, "to_dicts"):
        bars = bars.to_dicts()
    if cfg.live:
        raise ValueError(
            "fivemin jest PAPER ONLY (Polymarket wykluczony jako arena "
            "wykonawcza — user banned w PL); live = wyłącznie Etap 5 desku")
    if not bars:
        return {"error": "brak świec"}

    window_ms = cfg.window_s * 1000
    ts0 = int(bars[0]["ts_ms"])
    ts_last = int(bars[-1]["ts_ms"])
    first_window = -(-ts0 // window_ms) * window_ms  # ceil
    records: "list[dict]" = []
    day_pnl: "dict[str, float]" = {}
    cash = 0.0
    fees = 0.0
    entered = 0
    skipped = {"no_edge": 0, "price_band": 0, "no_data": 0, "paused": 0}

    for w_start in range(first_window, ts_last - window_ms + 1, window_ms):
        w_end = w_start + window_ms
        t_decide = w_end - cfg.decision_offset_s * 1000
        oc = window_outcome(bars, w_start, w_end, cfg.twap_s)

        cur = _twap(bars, t_decide - cfg.twap_s * 1000, t_decide)
        if cur is None or oc["strike"] is None:
            skipped["no_data"] += 1
            continue

        # pauza po 3 stratnych dniach z rzędu (Risk @ZJPG123)
        if consecutive_losing_days(day_pnl) >= cfg.risk_pause_days:
            skipped["paused"] += 1
            records.append({"ts_ms": w_start, "action": "pause",
                            "reason": f"{cfg.risk_pause_days} stratne dni z rzędu"})
            continue

        # sigma z ostatnich 20 świec (log returns) do modelu ceny
        recent = [float(b["close"]) for b in bars
                  if t_decide - 20 * window_ms <= int(b["ts_ms"]) < t_decide]
        if len(recent) < 10:
            skipped["no_data"] += 1
            continue
        rets = [math.log(recent[i] / recent[i - 1])
                for i in range(1, len(recent)) if recent[i - 1] > 0]
        sigma = (sum((r - sum(rets) / len(rets)) ** 2 for r in rets)
                 / max(len(rets) - 1, 1)) ** 0.5 if rets else 1e-6

        dist = cur / oc["strike"] - 1.0 if oc["strike"] > 0 else 0.0
        p_up = model_price(dist, cfg.decision_offset_s, sigma)
        p_down = 1.0 - p_up  # inwariant 1UP + 1DOWN = $1

        # kupujemy TANĄ stronę, jeśli mieści się w pasie i ma przewagę
        side = "UP" if p_up <= p_down else "DOWN"
        price = min(p_up, p_down)
        if not (cfg.min_price <= price <= cfg.max_price):
            skipped["price_band"] += 1
            records.append({"ts_ms": w_start, "action": "skip",
                            "reason": f"cena {price:.2f} poza pasem "
                                      f"[{cfg.min_price}, {cfg.max_price}]"})
            continue
        if (1.0 - price) - price < cfg.edge_min + cfg.fee_rate:
            skipped["no_edge"] += 1
            records.append({"ts_ms": w_start, "action": "skip",
                            "reason": f"brak przewagi (p={1 - price:.2f}, "
                                      f"cena={price:.2f})"})
            continue

        # PAPER fill: udział po modeled price, rozliczenie $1 / $0.50(void)
        qty = 1.0 / price  # ~1 USD notional na okno (skalowanie = equity/risk)
        fee = qty * price * cfg.fee_rate
        fees += fee
        payout = None
        if oc["outcome"] == "void":
            payout = 0.50 * qty
        elif oc["outcome"] == side:
            payout = 1.0 * qty
        pnl = (payout - qty * price - fee) if payout else -qty * price - fee
        cash += pnl
        entered += 1
        day = datetime.fromtimestamp(w_end / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        day_pnl[day] = day_pnl.get(day, 0.0) + pnl
        records.append({
            "ts_ms": w_start, "action": "buy", "side": side, "price": price,
            "qty": qty, "outcome": oc["outcome"], "strike": oc["strike"],
            "settle": oc["settle"], "pnl_usd": round(pnl, 4),
        })

    summary = {
        "paper_only": PAPER_ONLY,
        "windows_seen": (ts_last - ts0) // window_ms,
        "entered": entered,
        "skipped": skipped,
        "skip_rate": (1 - entered / max(entered + sum(
            skipped[k] for k in ("no_edge", "price_band", "paused")), 1)),
        "wins": sum(1 for r in records if r.get("action") == "buy"
                    and (r["outcome"] == r["side"] or r["outcome"] == "void")),
        "fees_usd": round(fees, 2),
        "pnl_usd": round(cash, 2),
        "day_pnl": {k: round(v, 2) for k, v in sorted(day_pnl.items())},
        "note": "ceny udziału = heurystyka (brak replay CLOB); badamy selekcję "
                "okien, nie realny PnL; rozliczenie TWAP 60s spłaszcza końcówkę",
    }
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(
            {"summary": summary, "records": records}, ensure_ascii=False,
            default=str), encoding="utf-8")
    return summary
