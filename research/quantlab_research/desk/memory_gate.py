"""Pamięć strat jako twardy filtr — „memory can only say no" (@0xGull).

Wzorzec z artykułu „How to Connect Grok Bot to All Your Trading Platforms"
(3,97M wyświetleń): każda strata zamienia się w rekord pamięci (pattern +
fakty wejścia + wynik + lekcja), a przed każdym NOWYM wejściem pamięć
porównuje kontekst z historią. **Pamięć decyduje CZY, nigdy JAK DUŻO** —
nigdy nie zmienia rozmiaru pozycji, tylko blokuje (SKIP) albo przepuszcza
z flagą WATCH (>=60, <80). Poniżej progu = clear.

Różnice wobec oryginału (uczciwie):
- nasze patterny dotyczą krypto/FX na świecach, nie pump.fun (dev wallet,
  bundles, snipers — tego nie mamy w danych),
- warunki są DETERMINISTYCZNE (progi na fakty wejścia), nie LLM-owe,
- skip-y logujemy do JSONL → „niedzielny audyt" liczy skuteczność bloków
  (dumped / flat / up) na danych, które przyszły PÓŹNIEJ — bez look-ahead.

Format rekordu wzorowany na tradememory-protocol (mnemox-ai, MIT):
brakujące pole = None („missing") — zgadywany fakt jest gorszy niż brak.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path


def _nz(v) -> "float | None":
    """NaN → None („missing"); zgadywany fakt jest gorszy niż brak."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f

# -- progi tagowania (deterministyczne; skalowane na krypto 1m) ---------
ROC_CHASE = 0.03          # |cena/cena[-3] - 1| >= 3% w 3 świecach przed wejściem
RSI_KNIFE = 25.0          # long przy RSI <= 25 = łapanie spadającego noża
RSI_BLOWOFF = 75.0        # short przy RSI >= 75 = szortowanie wydmuchu
BB_SQUEEZE = 0.004        # breakout z bandwidth < 0.4% = fałszywe przebicie
VOL_SPIKE_RATIO = 3.0     # wolumen >= 3x vol_sma = szum/stop-hunt
SKIP = 80.0               # match_score >= 80 → SKIP
WATCH = 60.0              # 60–79 → WATCH (przepuszczone z flagą), <60 → clear


def entry_facts(
    closes: "list[float]",
    ind_row: dict,
    position_sign: float,
    volume_ratio: float,
) -> dict:
    """Fakty wejścia (bez look-ahead: tylko dane do tej świecy włącznie)."""
    roc3 = None
    if len(closes) >= 4 and closes[-4] > 0:
        roc3 = closes[-1] / closes[-4] - 1.0
    atr = _nz(ind_row.get("atr"))
    rsi = _nz(ind_row.get("rsi"))
    bb_bw = _nz(ind_row.get("bb_bw"))
    return {
        "roc3": _nz(roc3),
        "rsi": rsi,
        "atr_pct": (atr / closes[-1]) if atr is not None and closes else None,
        "bb_bw": bb_bw,
        "vol_ratio": _nz(volume_ratio),
        "side": "long" if position_sign > 0 else ("short" if position_sign < 0 else None),
    }


def classify_entry(facts: dict) -> str:
    """Jeden pattern na stratę; przy kilku — ten, który pojawia się
    pierwszy w tej kolejności (zasada z artykułu)."""
    side = facts.get("side")
    roc3 = facts.get("roc3")
    rsi = facts.get("rsi")
    bb_bw = facts.get("bb_bw")
    vol_ratio = facts.get("vol_ratio")

    if roc3 is not None and abs(roc3) >= ROC_CHASE:
        return "chase_vertical_run"
    if side == "long" and rsi is not None and rsi <= RSI_KNIFE:
        return "catch_falling_knife"
    if side == "short" and rsi is not None and rsi >= RSI_BLOWOFF:
        return "short_blowoff_top"
    if bb_bw is not None and bb_bw <= BB_SQUEEZE:
        return "squeeze_false_break"
    if vol_ratio is not None and vol_ratio >= VOL_SPIKE_RATIO:
        return "volume_spike_noise"
    return "generic_stop_loss"


@dataclass
class MemoryVerdict:
    allowed: bool
    level: str          # "skip" | "watch" | "clear" | "no_match"
    pattern: "str | None"
    score: float
    reason: str


class LossMemory:
    """JSONL pamięci strat + skipów. Twarda brama PRZED sygnałem.

    Pattern jest „uzbrojony" po min_losses strat w tym samym warunku —
    pojedyncza strata nie wystarcza (filtr nie może być losem jednego
    dnia). Brama NIGDY nie zmienia rozmiaru; jej jedyne wyjścia to
    skip / watch / clear.
    """

    def __init__(self, path: "str | Path", min_losses_to_arm: int = 3):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.min_losses_to_arm = min_losses_to_arm
        self.records: list[dict] = []

    # -- trwałość --------------------------------------------------------
    def _append(self, rec: dict) -> None:
        self.records.append(rec)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")

    def load(self) -> int:
        """Wczytaj rekordy z dysku (po restarcie pamięć nie resetuje się)."""
        self.records = []
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").strip().splitlines():
                if line.strip():
                    self.records.append(json.loads(line))
        return len(self.records)

    # -- zapis -----------------------------------------------------------
    def record_loss(
        self,
        facts: dict,
        ts_ms: int,
        symbol: str,
        result_usd: float,
        entry_reason: str = "missing",
    ) -> dict:
        pattern = classify_entry(facts)
        clean = {k: (None if v is None else v) for k, v in facts.items()}
        rec = {
            "type": "loss",
            "record_id": f"L-{len([r for r in self.records if r.get('type') == 'loss']) + 1:04d}",
            "ts_ms": ts_ms,
            "symbol": symbol,
            "pattern": pattern,
            "facts": clean,
            "entry_reason": entry_reason or "missing",
            "result_usd": round(float(result_usd), 2),
            "lesson": f"skip new entries matching {pattern} (armed at {self.min_losses_to_arm} losses)",
        }
        self._append(rec)
        return rec

    def record_skip(self, ts_ms: int, pattern: str, score: float, price: float) -> dict:
        rec = {
            "type": "skip",
            "ts_ms": ts_ms,
            "pattern": pattern,
            "match_score": round(float(score), 1),
            "price": price,
        }
        self._append(rec)
        return rec

    # -- odczyt stanu ------------------------------------------------------
    def losses_for(self, pattern: str) -> list[dict]:
        return [r for r in self.records if r.get("type") == "loss" and r.get("pattern") == pattern]

    def armed(self, pattern: str) -> bool:
        return len(self.losses_for(pattern)) >= self.min_losses_to_arm

    def skips(self) -> list[dict]:
        return [r for r in self.records if r.get("type") == "skip"]

    def stats(self) -> dict:
        out = {}
        for r in self.records:
            if r.get("type") != "loss":
                continue
            p = r["pattern"]
            s = out.setdefault(p, {"n": 0, "total_loss_usd": 0.0})
            s["n"] += 1
            s["total_loss_usd"] += r.get("result_usd", 0.0)
        return {p: {**s, "armed": s["n"] >= self.min_losses_to_arm} for p, s in sorted(out.items())}

    # -- brama -------------------------------------------------------------
    def _fact_score(self, facts: dict, key: str, threshold: float, worse_than_high: bool) -> float:
        """0–100: jak bardzo fakt przekracza próg patternu (100 = mocno)."""
        v = facts.get(key)
        if v is None:
            return 0.0
        ratio = v / threshold if threshold > 0 else 0.0
        if worse_than_high:
            ratio = 1.0 / ratio if ratio > 0 else 0.0
        if ratio < 1.0:
            return 0.0
        return min(100.0, 60.0 + (ratio - 1.0) * 40.0)

    def check(self, facts: dict) -> MemoryVerdict:
        """Brama na NOWE wejście. Deterministyczna, bez LLM, bez zmiany size."""
        side = facts.get("side")
        if side is None:
            return MemoryVerdict(True, "no_match", None, 0.0, "brak ekspozycji do sprawdzenia")
        best: "tuple[float, str] | None" = None  # (score, pattern)
        candidates: "list[tuple[str, float]]" = []

        roc3 = facts.get("roc3")
        if self.armed("chase_vertical_run") and roc3 is not None and abs(roc3) >= ROC_CHASE:
            if (roc3 > 0) == (side == "long"):  # chase w kierunku wejścia
                candidates.append(("chase_vertical_run", self._fact_score(facts, "roc3", ROC_CHASE, False)))
        if self.armed("catch_falling_knife") and side == "long":
            candidates.append(("catch_falling_knife", self._fact_score(facts, "rsi", RSI_KNIFE, True)))
        if self.armed("short_blowoff_top") and side == "short":
            candidates.append(("short_blowoff_top", self._fact_score(facts, "rsi", RSI_BLOWOFF, False)))
        if self.armed("squeeze_false_break"):
            candidates.append(("squeeze_false_break", self._fact_score(facts, "bb_bw", BB_SQUEEZE, True)))
        if self.armed("volume_spike_noise"):
            candidates.append(("volume_spike_noise", self._fact_score(facts, "vol_ratio", VOL_SPIKE_RATIO, False)))

        for pattern, score in candidates:
            if best is None or score > best[0]:
                best = (score, pattern)
        if best is None:
            return MemoryVerdict(True, "no_match", None, 0.0, "brak uzbrojonych patternów pasujących")

        score, pattern = best
        if score >= SKIP:
            return MemoryVerdict(False, "skip", pattern, score,
                                 f"memory_gate: SKIP {pattern} score={score:.0f}")
        if score >= WATCH:
            return MemoryVerdict(True, "watch", pattern, score,
                                 f"memory_gate: WATCH {pattern} score={score:.0f} (size bez zmian)")
        return MemoryVerdict(True, "clear", pattern, score, "memory_gate: clear")


# -- niedzielny audyt skipów --------------------------------------------
def audit_skips(
    skips: "list[dict]",
    bars: "list[dict]",
    horizon: int = 60,
    dump_pct: float = 0.10,
    up_pct: float = 0.05,
) -> dict:
    """Skuteczność bloków: co zrobiła cena N świec PO skipie?

    dumped  — cena <= (1 - dump_pct) * cena_skipa (pamięć uratowała),
    flat    — pomiędzy, up    — cena >= (1 + up_pct) * cena_skipa
              (pamięć omyliła się; „za dużo up = pamięć zbyt luźna").
    Tylko skipi, dla których mam pełny horyzont (bez look-ahead w decyzyjne).
    """
    by_ts = {int(b["ts_ms"]): float(b["close"]) for b in bars}
    counts = {"dumped": 0, "flat": 0, "up": 0, "pending": 0}
    per_pattern: "dict[str, dict]" = {}
    for s in skips:
        ts0 = int(s["ts_ms"])
        p0 = float(s["price"])
        # pierwsza świeca >= ts0 + horizon
        later = [b["ts_ms"] for b in bars if int(b["ts_ms"]) >= ts0 + horizon * 60_000]
        if not later or p0 <= 0:
            counts["pending"] += 1
            continue
        p1 = by_ts.get(min(later, key=lambda t: abs(t - (ts0 + horizon * 60_000))))
        if p1 is None:
            counts["pending"] += 1
            continue
        change = p1 / p0 - 1.0
        verdict = "dumped" if change <= -dump_pct else ("up" if change >= up_pct else "flat")
        counts[verdict] += 1
        pp = per_pattern.setdefault(s["pattern"], {"dumped": 0, "flat": 0, "up": 0})
        pp[verdict] += 1
    total = counts["dumped"] + counts["flat"] + counts["up"]
    return {
        "counts": counts,
        "per_pattern": per_pattern,
        "save_rate": (counts["dumped"] / total) if total else None,
        "miss_rate": (counts["up"] / total) if total else None,
        "note": "miss_rate > 20% = pamięć zbyt luźna (zasada z artykułu)",
    }
