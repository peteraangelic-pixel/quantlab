"""Testy pamięci strat: classify → bramka → auto-rekord → audyt skipów.

Zasada z artykułu @0xGull: pamięć decyduje CZY, nigdy JAK DUŻO; pojedyncza
strata nie uzbraja patternu; brakujące fakty = missing (nie zgadujemy);
audyt skipów liczy dumped/flat/up bez look-ahead.
"""

from __future__ import annotations

import json

import pytest

from quantlab_research.desk.desk import Desk, DeskConfig
from quantlab_research.desk.memory_gate import (
    BB_SQUEEZE,
    RSI_BLOWOFF,
    RSI_KNIFE,
    ROC_CHASE,
    VOL_SPIKE_RATIO,
    LossMemory,
    audit_skips,
    classify_entry,
    entry_facts,
)
from quantlab_research.desk.synthetic import generate_bars, generate_ticks
from quantlab_research.desk.bars import ticks_to_bars


def _facts(side="long", roc3=0.001, rsi=50.0, bb_bw=0.01, vol_ratio=1.0, atr=0.3, price=100.0):
    # closes[-4] = cena bazowa, closes[-1] = cena po roc3 → entry_facts policzy dokładnie roc3
    closes = [price, price, price, price * (1 + roc3)]
    return entry_facts(closes, {"rsi": rsi, "bb_bw": bb_bw, "atr": atr, "vol_sma": None},
                       1.0 if side == "long" else -1.0, vol_ratio)


# ------------------------------------------------------------ classify
def test_classify_patterns_deterministic() -> None:
    assert classify_entry(_facts(side="long", roc3=0.05)) == "chase_vertical_run"
    assert classify_entry(_facts(side="short", roc3=-0.05)) == "chase_vertical_run"
    assert classify_entry(_facts(side="long", rsi=20.0)) == "catch_falling_knife"
    assert classify_entry(_facts(side="short", rsi=80.0)) == "short_blowoff_top"
    assert classify_entry(_facts(bb_bw=BB_SQUEEZE / 2)) == "squeeze_false_break"
    assert classify_entry(_facts(vol_ratio=VOL_SPIKE_RATIO + 1)) == "volume_spike_noise"
    assert classify_entry(_facts()) == "generic_stop_loss"


def test_entry_facts_missing_are_none_not_zero() -> None:
    # brak wskaźników (NaN) → None; zero byłoby „fałszywym faktem"
    f = entry_facts([100.0, 100.0, 100.0, 100.0],
                    {"rsi": float("nan"), "bb_bw": float("nan"), "atr": float("nan")},
                    1.0, None)
    assert f["rsi"] is None and f["bb_bw"] is None and f["atr_pct"] is None
    assert f["vol_ratio"] is None and f["side"] == "long"


# ---------------------------------------------------------------- gate
def test_gate_arms_after_min_losses_and_blocks() -> None:
    import tempfile, pathlib
    mem = LossMemory(pathlib.Path(tempfile.mkdtemp()) / "mem.jsonl", min_losses_to_arm=3)
    facts = _facts(side="long", roc3=0.08)  # mocno ponad próg → score 100 → skip
    # pojedyncza strata NIE uzbraja
    mem.record_loss(facts, ts_ms=0, symbol="T", result_usd=-50.0)
    assert not mem.armed("chase_vertical_run")
    assert mem.check(facts).allowed
    mem.record_loss(facts, ts_ms=1, symbol="T", result_usd=-40.0)
    assert not mem.armed("chase_vertical_run")
    mem.record_loss(facts, ts_ms=2, symbol="T", result_usd=-30.0)
    assert mem.armed("chase_vertical_run")
    v = mem.check(facts)
    assert not v.allowed and v.level == "skip" and v.pattern == "chase_vertical_run"
    assert v.score == 100.0


def test_gate_watch_band_never_resizes() -> None:
    import tempfile, pathlib
    mem = LossMemory(pathlib.Path(tempfile.mkdtemp()) / "mem.jsonl")
    for _ in range(3):
        mem.record_loss(_facts(side="long", roc3=0.031), 0, "T", -10.0)
    facts = _facts(side="long", roc3=0.031)  # tuż nad progiem → watch (60–79)
    v = mem.check(facts)
    assert v.allowed and v.level == "watch"
    # memoria NIE podaje rozmiaru — brak pola size/target w verdikcie
    assert not hasattr(v, "target_weight")
    # tuż POD progiem → clear (no match)
    assert mem.check(_facts(side="long", roc3=0.005)).level == "no_match"


def test_gate_blocks_only_matching_side() -> None:
    import tempfile, pathlib
    mem = LossMemory(pathlib.Path(tempfile.mkdtemp()) / "mem.jsonl")
    for _ in range(3):
        mem.record_loss(_facts(side="long", roc3=0.08), 0, "T", -10.0)
    # strata po chase LONG: short w tym samym skoku nie pasuje do wzorca
    assert mem.check(_facts(side="short", roc3=0.08)).level == "no_match"


def test_memory_persistence_load(tmp_path) -> None:
    mem = LossMemory(tmp_path / "mem.jsonl")
    mem.record_loss(_facts(roc3=0.09), 123, "T", -7.0)
    mem.record_skip(124, "chase_vertical_run", 95.0, 101.5)
    mem2 = LossMemory(tmp_path / "mem.jsonl")
    n = mem2.load()
    assert n == 2
    assert mem2.armed("chase_vertical_run") is False  # 1 strata < min
    assert len(mem2.skips()) == 1
    rec = json.loads((tmp_path / "mem.jsonl").read_text().splitlines()[0])
    assert rec["type"] == "loss" and rec["result_usd"] == -7.0 and rec["symbol"] == "T"


# ---------------------------------------------------------- desk integracja
def test_desk_records_losses_to_memory(tmp_path) -> None:
    """Stratne round-tripy desku automatycznie stają się rekordami pamięci."""
    bars = generate_bars(n=800, seed=7)
    mem = LossMemory(tmp_path / "mem.jsonl")
    d = Desk(DeskConfig(strategy="macd"), memory=mem)
    d.run(bars)
    losses = [r for r in mem.records if r["type"] == "loss"]
    assert len(losses) >= 1
    assert all(r["result_usd"] < 0 for r in losses)
    assert all(r["pattern"] in {
        "chase_vertical_run", "catch_falling_knife", "short_blowoff_top",
        "squeeze_false_break", "volume_spike_noise", "generic_stop_loss",
    } for r in losses)
    # każdy rekord ma komplet pól kluczowych (missing tylko w faktach)
    assert all({"record_id", "ts_ms", "pattern", "facts", "entry_reason", "result_usd", "lesson"} <= set(r) for r in losses)


def test_desk_gate_blocks_after_armed(tmp_path) -> None:
    """Po uzbrojeniu patternu desk NIE otwiera wejścia o tym profilu."""
    bars = generate_bars(n=600, seed=5)
    mem = LossMemory(tmp_path / "mem.jsonl")
    # uzbrój ręcznie chase (fakty jak w rekordach)
    for _ in range(3):
        mem.record_loss(_facts(side="long", roc3=0.08), 0, "SYNTH", -10.0)
    d = Desk(DeskConfig(strategy="macd"), memory=mem)
    s = d.run(bars)
    blocked = [x for x in d.decisions if x["memory"] and x["memory"]["level"] == "skip"]
    # desk miał strategię działającą; skipy tylko jeśli sygnał pasował do wzorca
    assert all(not x["allowed"] for x in blocked)
    assert all("memory_gate" in x["risk_reason"] for x in blocked)
    # skipy trafiły do rejestru (audyt będzie miał materiał)
    assert len(mem.skips()) == len(blocked)


def test_desk_snapshot_has_memory_summary(tmp_path) -> None:
    mem = LossMemory(tmp_path / "mem.jsonl")
    d = Desk(DeskConfig(strategy="rsi"), memory=mem)
    d.run(generate_bars(n=200, seed=5))
    snap = d.snapshot(tail=50)
    assert snap["memory"] is not None
    assert set(snap["memory"].keys()) == {"losses", "skips", "stats"}


# ------------------------------------------------------------------ audyt
def test_audit_skips_counts_dumped_flat_up() -> None:
    # skip w cenie 100 na ts=0; świecy co minutę
    skips = [{"type": "skip", "ts_ms": 0, "pattern": "chase_vertical_run",
              "match_score": 100.0, "price": 100.0}]
    bars = [{"ts_ms": i * 60_000, "symbol": "T", "open": 100, "high": 100,
             "low": 100, "close": c, "volume": 0, "ticks": 0}
            for i, c in enumerate([100, 100, 100, 85, 102, 120])]
    a = audit_skips(skips, bars, horizon=3, dump_pct=0.10, up_pct=0.05)
    # horyzont 3 świec od ts=0 → świeca ts=180s: 85 → dumped; brak dalszych skipów
    assert a["counts"]["dumped"] == 1
    assert a["save_rate"] == 1.0
    assert a["per_pattern"]["chase_vertical_run"]["dumped"] == 1


def test_audit_skips_full_mix_and_pending() -> None:
    skips = [
        {"type": "skip", "ts_ms": 0, "pattern": "p1", "match_score": 90, "price": 100.0},        # idx4: 103 → flat
        {"type": "skip", "ts_ms": 60_000, "pattern": "p2", "match_score": 90, "price": 100.0},   # idx5: 121 → up
        {"type": "skip", "ts_ms": 180_000, "pattern": "p3", "match_score": 90, "price": 100.0},  # idx7: 88 → dumped
        {"type": "skip", "ts_ms": 10_000_000, "pattern": "p4", "match_score": 90, "price": 100.0},  # poza danymi
    ]
    closes = [100, 100, 100, 100, 103, 121, 100, 88]
    bars = [{"ts_ms": i * 60_000, "symbol": "T", "open": c, "high": c, "low": c,
             "close": c, "volume": 0, "ticks": 0} for i, c in enumerate(closes)]
    a = audit_skips(skips, bars, horizon=4, dump_pct=0.10, up_pct=0.05)
    assert a["counts"]["flat"] == 1
    assert a["counts"]["up"] == 1
    assert a["counts"]["dumped"] == 1
    assert a["counts"]["pending"] == 1
    assert a["save_rate"] == pytest.approx(1 / 3)
    assert a["note"].startswith("miss_rate")


def test_audit_uses_real_bars_pipeline(tmp_path) -> None:
    """E2E: ticki → świece → desk z pamięcią → audyt skipów na świecach."""
    ticks = generate_ticks(n=20_000, seed=11)
    bars = ticks_to_bars(ticks, "1m")
    mem = LossMemory(tmp_path / "mem.jsonl")
    d = Desk(DeskConfig(strategy="macd"), memory=mem)
    d.run(bars)
    if mem.skips():  # gdy były skipy, audyt musi policzyć bez błędu
        a = audit_skips(mem.skips(), d.bars, horizon=30)
        assert set(a["counts"].keys()) == {"dumped", "flat", "up", "pending"}
