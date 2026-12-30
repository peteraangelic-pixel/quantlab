"""Mostek do tradememory-protocol (mnemox-ai, MIT) — opcjonalny plugin MCP.

tradememory-protocol to MCP-serwer pamięci tradingowej (7 narzędzi, SHA-256
audyt, feature-complete 2026-08): **nie egzekwuje zleceń** — to się zgadza
z DECISIONS.md (LLM poza pętlą decyzyjną). Nasi klienci korzystają z niego
tak:

1. **Format rekordu** — `to_tm_record()` konwertuje nasze rekordy strat
   z `memory_gate.py` na schemat tradememory (pattern / facts /
   entry_reason / result / lesson / record_id L-NNNN).
2. **Łańcuch audytu** — jak w oryginale: każdy rekord ma `hash` = SHA-256
   kanonicznego JSON + poprzedniego hasha; `verify_chain()` wykrywa każdą
   manipulację historią („Sunday check" @0xGull: nie da się po fakcie
   wycofać lekcji).
3. **Realny serwer jako plugin** — opcjonalnie, poza tym repo:
   `claude mcp add tradememory -- uvx tradememory-protocol` (albo npx —
   patrz README projektu); nasz eksport wchodzi jako import początkowy.
   Ten moduł NIE uruchamia zewnętrznego serwera i nie wymaga go.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

GENESIS = "0" * 64


def _canonical(obj: dict) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def to_tm_record(loss: dict, prev_hash: str = GENESIS) -> dict:
    """Rekord straty z memory_gate → rekord tradememory (bez look-ahead:
    kopiujemy pola 1:1, uzupełniamy tylko audyt)."""
    body = {
        "record_id": loss.get("record_id", "missing"),
        "ts_ms": loss.get("ts_ms"),
        "symbol": loss.get("symbol", "missing"),
        "pattern": loss.get("pattern", "missing"),
        "facts": loss.get("facts", {}),
        "entry_reason": loss.get("entry_reason", "missing"),
        "result_usd": loss.get("result_usd"),
        "lesson": loss.get("lesson", "missing"),
        "prev_hash": prev_hash,
    }
    body["hash"] = _sha256(_canonical(body))
    return body


def export_tradememory(memory_jsonl: "str | Path",
                       out_jsonl: "str | Path") -> dict:
    """Eksport pamięci strat do formatu tradememory z łańcuchem SHA-256."""
    src = Path(memory_jsonl)
    dst = Path(out_jsonl)
    dst.parent.mkdir(parents=True, exist_ok=True)
    prev = GENESIS
    n = 0
    with dst.open("w", encoding="utf-8") as fh:
        for line in src.read_text(encoding="utf-8").strip().splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("type") != "loss":
                continue  # skipy zostają lokalnie — tradememory to księga lekcji
            tm = to_tm_record(rec, prev)
            fh.write(json.dumps(tm, ensure_ascii=False) + "\n")
            prev = tm["hash"]
            n += 1
    return {"exported": n, "out": str(dst), "head_hash": prev}


def verify_chain(tm_jsonl: "str | Path") -> dict:
    """Weryfikacja łańcucha: każdy hash = SHA-256(kanoniczny korpus + prev)."""
    prev = GENESIS
    checked = 0
    for line in Path(tm_jsonl).read_text(encoding="utf-8").strip().splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        expected = dict(rec)
        claimed = expected.pop("hash")
        expected["prev_hash"] = prev
        if _sha256(_canonical(expected)) != claimed:
            return {"valid": False, "broken_at": rec.get("record_id"),
                    "checked": checked}
        prev = claimed
        checked += 1
    return {"valid": True, "broken_at": None, "checked": checked}
