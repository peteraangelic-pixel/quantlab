"""Testy mostka tradememory-protocol — punkt 7 z listy postów.

Rekordy strat → schemat tradememory (pattern/facts/entry_reason/result/
lesson) + łańcuch SHA-256 (jak w oryginale); manipulacja historią jest
wykrywalna. Plugin jest OPCJONALNY — eksport działa bez sieci.
"""

from __future__ import annotations

import json

from quantlab_research.desk.desk import Desk, DeskConfig
from quantlab_research.desk.memory_gate import LossMemory
from quantlab_research.desk.synthetic import generate_bars
from quantlab_research.desk.tradememory import (
    export_tradememory,
    to_tm_record,
    verify_chain,
)


def _mem_with_losses(tmp_path):
    mem = LossMemory(tmp_path / "mem.jsonl")
    facts = {"roc3": 0.04, "rsi": 62.0, "bb_bw": 0.006, "atr_pct": 0.004,
             "vol_ratio": 1.2, "side": "long"}
    mem.record_loss(facts, ts_ms=1_000, symbol="BTCUSD", result_usd=-12.5,
                    entry_reason="macd_hist>0")
    mem.record_loss({**facts, "side": "short"}, ts_ms=2_000,
                    symbol="BTCUSD", result_usd=-7.1)
    return mem


def test_tm_record_has_protocol_fields(tmp_path) -> None:
    mem = _mem_with_losses(tmp_path)
    loss = [r for r in mem.records if r["type"] == "loss"][0]
    tm = to_tm_record(loss)
    for field in ("record_id", "ts_ms", "symbol", "pattern", "facts",
                  "entry_reason", "result_usd", "lesson", "prev_hash", "hash"):
        assert field in tm
    assert tm["hash"] != tm["prev_hash"]


def test_export_writes_hash_chain(tmp_path) -> None:
    mem = _mem_with_losses(tmp_path)
    out = tmp_path / "tm.jsonl"
    r = export_tradememory(tmp_path / "mem.jsonl", out)
    assert r["exported"] == 2
    lines = [json.loads(l) for l in out.read_text().splitlines()]
    # łańcuch: drugi rekord odwołuje się do hasha pierwszego
    assert lines[0]["prev_hash"] == "0" * 64
    assert lines[1]["prev_hash"] == lines[0]["hash"]
    assert verify_chain(out)["valid"] is True


def test_verify_detects_tampering(tmp_path) -> None:
    mem = _mem_with_losses(tmp_path)
    out = tmp_path / "tm.jsonl"
    export_tradememory(tmp_path / "mem.jsonl", out)
    # zmieniamy wynik historyczny („nie da się wycofać lekcji")
    lines = out.read_text().splitlines()
    rec = json.loads(lines[1])
    rec["result_usd"] = 99.0  # ktoś „poprawia" stratę na zysk
    lines[1] = json.dumps(rec, ensure_ascii=False)
    out.write_text("\n".join(lines))
    v = verify_chain(out)
    assert v["valid"] is False and v["broken_at"] is not None


def test_export_skips_skip_records(tmp_path) -> None:
    mem = _mem_with_losses(tmp_path)
    mem.record_skip(3_000, "chase_vertical_run", 95.0, 101.5)
    out = tmp_path / "tm.jsonl"
    r = export_tradememory(tmp_path / "mem.jsonl", out)
    assert r["exported"] == 2  # skipy nie wchodzą do księgi lekcji


def test_e2e_desk_losses_export_and_verify(tmp_path) -> None:
    bars = generate_bars(n=800, seed=7)
    mem = LossMemory(tmp_path / "mem.jsonl")
    Desk(DeskConfig(strategy="macd"), memory=mem).run(bars)
    out = tmp_path / "tm.jsonl"
    r = export_tradememory(tmp_path / "mem.jsonl", out)
    if r["exported"] > 0:
        assert verify_chain(out)["checked"] == r["exported"]
    else:
        assert verify_chain(out)["valid"] is True  # pusty łańcuch = poprawny
