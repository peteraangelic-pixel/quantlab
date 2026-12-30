"""Testy bramy zatwierdzeń ticket-ID (wzorzec HyperGrok) — punkt 4.

Zasady do przetestowania: LLM prosi (request), człowiek zatwierdza poza
czatem, ticket działa DOKŁADNIE RAZ, wygasa (TTL), akcje redukujące ryzyko
(kill) przechodzą bez ticketu, mutujące bez ticketu = odmowa + auto-request.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from quantlab_research.desk.approvals import ApprovalError, ApprovalGate
from quantlab_research.desk.desk import Desk, DeskConfig
from quantlab_research.desk.mcp_server import create_mcp


# --------------------------------------------------------------- gate
def test_request_then_consume_without_approval_fails(tmp_path) -> None:
    g = ApprovalGate(tmp_path / "appr.jsonl")
    t = g.request("set_risk", {"name": "max_daily_loss_pct", "value": 0.02})
    assert t["status"] == "pending" and t["ticket_id"] == "T-0001"
    with pytest.raises(ApprovalError, match="pending"):
        g.consume(t["ticket_id"], "set_risk")


def test_full_lifecycle_one_time_use(tmp_path) -> None:
    g = ApprovalGate(tmp_path / "appr.jsonl")
    t = g.request("resume", reason="wznowienie po audycie")
    g.approve(t["ticket_id"], approved_by="human:ola")
    used = g.consume(t["ticket_id"], "resume")
    assert used["args"] == {}
    # drugi raz — ten sam ticket NIE działa
    with pytest.raises(ApprovalError, match="used"):
        g.consume(t["ticket_id"], "resume")
    # ticket dla innej akcji — odmowa
    t2 = g.request("set_risk", {"name": "x", "value": 1})
    g.approve(t2["ticket_id"])
    with pytest.raises(ApprovalError, match="dla akcji 'set_risk'"):
        g.consume(t2["ticket_id"], "resume")


def test_ticket_expires(tmp_path) -> None:
    clock = {"ms": 1_000_000}
    g = ApprovalGate(tmp_path / "appr.jsonl", ttl_minutes=1,
                     now_ms=lambda: clock["ms"])
    t = g.request("set_risk", {"name": "n", "value": 2})
    clock["ms"] += 2 * 60_000  # 2 minuty później
    with pytest.raises(ApprovalError, match="wygasł"):
        g.approve(t["ticket_id"])


def test_deny_and_unknown_ticket(tmp_path) -> None:
    g = ApprovalGate(tmp_path / "appr.jsonl")
    t = g.request("resume")
    g.deny(t["ticket_id"])
    with pytest.raises(ApprovalError, match="denied"):
        g.consume(t["ticket_id"], "resume")
    with pytest.raises(ApprovalError, match="nieznany"):
        g.consume("T-9999", "resume")


def test_persistence_across_restart(tmp_path) -> None:
    g1 = ApprovalGate(tmp_path / "appr.jsonl")
    t = g1.request("set_risk", {"name": "max_position_units", "value": 10})
    g1.approve(t["ticket_id"])
    g2 = ApprovalGate(tmp_path / "appr.jsonl")  # „restart" serwera
    g2.consume(t["ticket_id"], "set_risk")      # nadal zatwierdzony
    assert [x["ticket_id"] for x in g2.list()] == ["T-0001"]


# ------------------------------------------------------------ MCP wiring
def _mcp():
    desk = Desk(DeskConfig(symbol="SYNTH", strategy="rsi"))
    mcp = create_mcp(desk)
    return mcp


def _call(mcp, name: str, args: "dict | None" = None):
    async def _run():
        res = await mcp.call_tool(name, args or {})
        text = res[0].text if isinstance(res, list) else res.content[0].text
        return json.loads(text)
    return asyncio.run(_run())


def test_mcp_mutating_without_ticket_creates_request(tmp_path) -> None:
    desk = Desk(DeskConfig(symbol="SYNTH", strategy="rsi"))
    mcp = create_mcp(desk)
    r = _call(mcp, "desk_resume")
    assert "error" in r and r["ticket"]["status"] == "pending"
    assert "desk_approve" in r["next_step"]


def test_mcp_full_approval_flow(tmp_path) -> None:
    desk = Desk(DeskConfig(symbol="SYNTH", strategy="rsi"))
    gate = ApprovalGate(tmp_path / "appr.jsonl")
    mcp = create_mcp(desk, approval=gate)
    # 1. request przez MCP
    t = _call(mcp, "desk_request_approval",
              {"action": "set_risk", "args_json": json.dumps(
                  {"name": "max_daily_loss_pct", "value": 0.02})})
    assert t["status"] == "pending"
    # 2. akcja bez zatwierdzenia → odmowa
    r0 = _call(mcp, "desk_set_risk", {"name": "max_daily_loss_pct",
                                      "value": 0.02, "ticket_id": t["ticket_id"]})
    assert "error" in r0 and "pending" in r0["error"]
    # 3. zatwierdzenie (kanał human)
    gate.approve(t["ticket_id"])
    # 4. akcja z ticketem → wykonana dokładnie raz
    r1 = _call(mcp, "desk_set_risk", {"name": "max_daily_loss_pct",
                                      "value": 0.02, "ticket_id": t["ticket_id"]})
    assert "error" not in r1
    assert desk.config.risk.max_daily_loss_pct == 0.02
    # 5. ponowne użycie tego samego ticketu → used
    r2 = _call(mcp, "desk_set_risk", {"name": "max_daily_loss_pct",
                                      "value": 0.05, "ticket_id": t["ticket_id"]})
    assert "used" in r2["error"]


def test_mcp_kill_needs_no_ticket_and_list_works(tmp_path) -> None:
    desk = Desk(DeskConfig(symbol="SYNTH", strategy="rsi"))
    mcp = create_mcp(desk)
    r = _call(mcp, "desk_kill", {"reason": "test"})
    assert r["kill_switch"] is True
    lst = _call(mcp, "desk_list_approvals")
    assert isinstance(lst, list)


def test_mcp_request_unknown_action_rejected() -> None:
    r = _call(_mcp(), "desk_request_approval", {"action": "launch_nukes"})
    assert "error" in r and "launch_nukes" in r["error"]
