"""Testy trend_followera: wejście na impulsie, trailing stop (cierpliwość),
limit czasu trzymania, cooldown po wyjściu."""

from quantlab_research.strategies import trend_follower


def t(ts: int, mid: float) -> dict:
    return {"recv_ts_ms": ts, "bid": mid - 0.01, "ask": mid + 0.01}


def test_enters_in_direction_of_move():
    # Wzrost o 5 bp w oknie -> long; symetrycznie spadek -> short.
    s = trend_follower(lots=1.0, lookback_ms=10_000, enter_bp=5.0)
    assert s(t(0, 100.0), 0.0) is None  # brak ruchu
    assert s(t(1000, 100.02), 0.0) is None  # 2 bp — za mało
    assert s(t(2000, 100.06), 0.0) == 1.0  # 6 bp — wejście long

    s2 = trend_follower(lots=1.0, lookback_ms=10_000, enter_bp=5.0)
    s2(t(0, 100.0), 0.0)
    assert s2(t(1000, 99.94), 0.0) == -1.0  # -6 bp — short


def test_trailing_stop_patience():
    # Tchórz (trail 1 bp) ucieka na cofnięciu, odważny (trail 10 bp) siedzi.
    coward = trend_follower(lookback_ms=10_000, enter_bp=1.0, trail_bp=1.0)
    brave = trend_follower(lookback_ms=10_000, enter_bp=1.0, trail_bp=10.0)
    ticks = [t(0, 100.0), t(1000, 100.05), t(2000, 100.10), t(3000, 100.07)]
    # obaj wchodzą na ticku 1 (5 bp)
    for s in (coward, brave):
        s(ticks[0], 0.0)
        assert s(ticks[1], 0.0) == 1.0
    # peak 100.10, potem cofnięcie o 3 bp: tchórz zamyka, odważny nie
    assert coward(ticks[2], 1.0) is None
    assert brave(ticks[2], 1.0) is None
    assert coward(ticks[3], 1.0) == 0.0
    assert brave(ticks[3], 1.0) is None


def test_max_hold_exit():
    s = trend_follower(lookback_ms=5_000, enter_bp=1.0, trail_bp=100.0, max_hold_ms=10_000)
    s(t(0, 100.0), 0.0)
    assert s(t(1000, 100.05), 0.0) == 1.0  # wejście
    assert s(t(5000, 100.05), 1.0) is None  # trzyma
    assert s(t(11_001, 100.05), 1.0) == 0.0  # limit czasu


def test_cooldown_blocks_reentry():
    s = trend_follower(
        lookback_ms=10_000, enter_bp=1.0, trail_bp=1.0, cooldown_ms=60_000
    )
    s(t(0, 100.0), 0.0)
    assert s(t(1000, 100.05), 0.0) == 1.0  # wejście na +5 bp
    assert s(t(2000, 100.02), 1.0) == 0.0  # trailing: cofka 3 bp od peaku
    # impuls wciąż w oknie, ale cooldown blokuje ponowne wejście
    assert s(t(3000, 100.06), 0.0) is None
    # po cooldownie wolno znowu (nowy impuls w oknie)
    assert s(t(63_000, 100.0), 0.0) is None  # reset okna
    assert s(t(64_000, 100.06), 0.0) == 1.0