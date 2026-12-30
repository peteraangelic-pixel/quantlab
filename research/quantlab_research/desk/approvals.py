"""Brama zatwierdzeń ticket-ID — wzorzec HyperGrok „Ask first".

Wzorzec z galleonlabs/hypergrok-trading-desk: akcje zmieniające stan desku
(limit ryzyka, wznowienie tradingu) NIE wykonują się z czatu wprost —
najpierw TICKET (ID, akcja, argumenty, wygaśnięcie), potem zatwierdzenie
poza czatem, dopiero wtedy „consume" wykonuje akcję dokładnie raz.
HyperGrok uzasadnia to tak: bot, który umie czytać aprobatę, umiałby ją
też napisać — dlatego zatwierdzenie jest poza kanałem AI.

Zasady quantlab (spójne z DECISIONS.md):
- LLM może ZAPROSIĆ o akcję (request), zatwierdza człowiek (approve),
- ticket działa DOKŁADNIE RAZ i wygasa (TTL domyślnie 10 min),
- akcje redukujące ryzyko (kill) NIE wymagają ticketu — redukcja ryzyka
  nie może być zablokowana biurokracją (ta sama zasada co flatten w desk.py),
- rejestr ticketów w JSONL — stan przeżywa restart serwera.
"""

from __future__ import annotations

import json
import time
from pathlib import Path


class ApprovalError(Exception):
    """Ticket brakujący/wygasły/użyty/niepasujący — akcja odrzucona."""


class ApprovalGate:
    def __init__(self, path: "str | Path", ttl_minutes: float = 10.0,
                 now_ms: "callable | None" = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.ttl_ms = int(ttl_minutes * 60_000)
        self._now = now_ms or (lambda: int(time.time() * 1000))
        self.tickets: list[dict] = []
        self.load()

    # -- trwałość ---------------------------------------------------------
    def load(self) -> int:
        """JSONL zawiera pełny audyt (request + zdarzenia); po wczytaniu
        kompaktujemy do NAJNOWSZEGO stanu per ticket (ostatni wygrywa)."""
        raw: list[dict] = []
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").strip().splitlines():
                if line.strip():
                    raw.append(json.loads(line))
        self.tickets = raw
        self._compact()
        return len(self.tickets)

    def _append(self, rec: dict) -> None:
        self.tickets.append(rec)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        self._compact()

    def _compact(self) -> None:
        """Najnowszy stan per ticket_id (pełny audyt zostaje w JSONL)."""
        latest: "dict[str, dict]" = {}
        order: "list[str]" = []
        for rec in self.tickets:
            tid = rec.get("ticket_id")
            if tid is None:
                continue
            if tid not in latest:
                order.append(tid)
            latest[tid] = rec
        self.tickets = [latest[tid] for tid in order]

    # -- lifecycle ticketu --------------------------------------------------
    def request(self, action: str, args: "dict | None" = None,
                reason: str = "", requested_by: str = "mcp") -> dict:
        # numeracja: max istniejącego numeru + 1 (rejestr ma zdarzenia
        # audytowe z tym samym ticket_id — nie wolno ich liczyć podwójnie)
        max_num = 0
        for t in self.tickets:
            try:
                max_num = max(max_num, int(str(t.get("ticket_id", "")).lstrip("T-") or 0))
            except ValueError:
                pass
        rec = {
            "ticket_id": f"T-{max_num + 1:04d}",
            "action": action,
            "args": dict(args or {}),
            "status": "pending",       # pending|approved|denied|used|expired
            "reason": reason,
            "requested_by": requested_by,
            "approved_by": None,
            "created_ms": self._now(),
            "expires_ms": self._now() + self.ttl_ms,
        }
        self._append(rec)
        return rec

    def approve(self, ticket_id: str, approved_by: str = "human") -> dict:
        t = self._get(ticket_id)
        if t["status"] == "expired" or (t["status"] == "pending"
                                        and self._now() > t["expires_ms"]):
            t["status"] = "expired"
            self._append({**t, "_event": "expired"})
            raise ApprovalError(f"{ticket_id} wygasł (TTL {self.ttl_ms // 60_000} min)")
        if t["status"] != "pending":
            raise ApprovalError(f"{ticket_id}: status={t['status']}, nie zatwierdzam")
        t["status"] = "approved"
        t["approved_by"] = approved_by
        self._append({**t, "_event": "approved"})
        return t

    def deny(self, ticket_id: str) -> dict:
        t = self._get(ticket_id)
        if t["status"] != "pending":
            raise ApprovalError(f"{ticket_id}: status={t['status']}, nie odrzucam")
        t["status"] = "denied"
        self._append({**t, "_event": "denied"})
        return t

    def consume(self, ticket_id: str, action: str) -> dict:
        """Przed wykonaniem akcji: weryfikuje i „zużywa" ticket."""
        t = self._get(ticket_id)
        if t["action"] != action:
            raise ApprovalError(
                f"{ticket_id} jest dla akcji {t['action']!r}, nie {action!r}")
        if t["status"] != "approved":
            raise ApprovalError(
                f"{ticket_id}: status={t['status']} (wymagane: approved — "
                f"zatwierdź poza czatem: desk_approve('{ticket_id}'))")
        if self._now() > t["expires_ms"]:
            t["status"] = "expired"
            self._append({**t, "_event": "expired"})
            raise ApprovalError(f"{ticket_id} wygasł przed wykonaniem")
        t["status"] = "used"
        self._append({**t, "_event": "used"})
        return t

    def _get(self, ticket_id: str) -> dict:
        for t in self.tickets:
            if t.get("ticket_id") == ticket_id:
                return t
        raise ApprovalError(f"nieznany ticket {ticket_id!r}")

    def list(self) -> list[dict]:
        return list(self.tickets)

    def pending(self) -> list[dict]:
        return [t for t in self.tickets if t["status"] == "pending"]
