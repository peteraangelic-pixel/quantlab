"""Testy silnika laboratorium 2026: geometria P_D i harmonogram slotow.

Sedno: `sufit ex post` musi byc liczony poprawnie, bo to on mowi, czy okno
w ogole zawiera dosc okazji, zeby bota pobic. Pierwsza wersja liczyla go
zachlannie chronologicznie i wychodzil PONIZEJ wyniku bota — czyli harness
nie potrafil odwzorowac nawet tego, co bot faktycznie zrobil.
"""

import numpy as np
import pytest

from quantlab_research.y2026_lab import (
    BE_LONG,
    SL_ABS,
    TP_ABS,
    TRAIL,
    apply_slots,
    schedule_by_value,
    sim_R_pd,
)


def _flat(n, px):
    return np.full(n, px, dtype=float), np.full(n, px, dtype=float)


def test_take_profit_daje_okolo_plus_jednego_R():
    n = 500
    mid = np.linspace(2000.0, 2000.0 + TP_ABS + 5, n)
    r, i_out = sim_R_pd(1, 2000.0, 0, n, mid, mid)
    assert r == pytest.approx(1.0 - 0.0002 * 2000.0 / SL_ABS, abs=1e-9)
    assert i_out < n - 1, "wyjscie musi nastapic na TP, nie na koncu danych"


def test_stop_loss_daje_okolo_minus_jednego_R():
    n = 500
    mid = np.linspace(2000.0, 2000.0 - SL_ABS - 5, n)
    r, _ = sim_R_pd(1, 2000.0, 0, n, mid, mid)
    assert r == pytest.approx(-1.0 - 0.0002 * 2000.0 / SL_ABS, abs=1e-9)


def test_trailing_rusza_dopiero_po_progu_BE():
    """Ruch mniejszy niz prog BE i powrot => trailing nieaktywny, pozycja
    zyje dalej (nie zamyka sie na 'stopie podciagnietym do niczego')."""
    n = 400
    up = np.linspace(2000.0, 2000.0 + BE_LONG - 5, n // 2)
    down = np.linspace(2000.0 + BE_LONG - 5, 2000.0 + 1.0, n - n // 2)
    mid = np.concatenate([up, down])
    r, i_out = sim_R_pd(1, 2000.0, 0, n, mid, mid)
    assert i_out == n - 1, "bez przekroczenia BE pozycja dozywa konca danych"
    assert r > -0.2

    # a po przekroczeniu progu BE trailing juz dziala
    up2 = np.linspace(2000.0, 2000.0 + BE_LONG + TRAIL + 20, n // 2)
    down2 = np.linspace(2000.0 + BE_LONG + TRAIL + 20, 2000.0, n - n // 2)
    r2, i_out2 = sim_R_pd(1, 2000.0, 0, n, np.concatenate([up2, down2]),
                          np.concatenate([up2, down2]))
    assert i_out2 < n - 1, "trailing musi domknac pozycje przed koncem danych"
    assert r2 > 0, "wyjscie po trailingu z zyskiem"


def test_short_jest_lustrzany():
    n = 500
    mid = np.linspace(2000.0, 2000.0 - TP_ABS - 5, n)
    r, _ = sim_R_pd(-1, 2000.0, 0, n, mid, mid)
    assert r == pytest.approx(1.0 - 0.0002 * 2000.0 / SL_ABS, abs=1e-9)


def test_sloty_licza_faktyczny_czas_trwania():
    # (wejscie, wyjscie, strona, R) — trzy pozycje nachodzace na siebie
    picks = [(0, 100, 1, 1.0), (10, 50, 1, 1.0), (20, 30, 1, 1.0)]
    out = apply_slots(picks)
    assert len(out) == 2, "MaxOpenPositions=2 blokuje trzecia"
    # po zamknieciu drugiej (tik 50) slot jest wolny
    picks2 = picks + [(60, 70, 1, 1.0)]
    assert len(apply_slots(picks2)) == 3


def test_harmonogram_po_wartosci_bierze_lepsze_pozycje():
    """Zachlannie chronologicznie dwie wczesne, dlugie i slabe pozycje zajmuja
    OBA sloty na dlugo; po wartosci wygrywaja pozniejsze, lepsze."""
    picks = [
        (0, 1000, 1, 0.1),
        (1, 1000, 1, 0.1),
        (10, 20, 1, 0.9),
        (30, 40, 1, 0.8),
    ]
    chrono = apply_slots(picks)
    by_value = schedule_by_value(picks)
    assert sum(p[3] for p in chrono) == pytest.approx(0.2)
    assert sum(p[3] for p in by_value) == pytest.approx(1.8), "0.9 + 0.8 + jedna 0.1"
    assert _max_concurrent(by_value) <= 2


def _max_concurrent(picks) -> int:
    """Ile pozycji jest otwartych naraz w najgorszym momencie."""
    events = []
    for i_in, i_out, _, _ in picks:
        events += [(i_in, 1), (i_out, -1)]
    cur = peak = 0
    for _, d in sorted(events):
        cur += d
        peak = max(peak, cur)
    return peak


def test_harmonogram_po_wartosci_nigdy_nie_lamie_pojemnosci():
    """Sprawdzanie pojemnosci tylko w chwili wejscia przepuszczalo trzy
    pozycje naraz i ZAWYZALO sufit — regresja na to."""
    rng = np.random.default_rng(0)
    for _ in range(50):
        picks = []
        for _ in range(40):
            a = int(rng.integers(0, 500))
            picks.append((a, a + int(rng.integers(1, 300)), 1, float(rng.normal())))
        assert _max_concurrent(schedule_by_value(picks)) <= 2
        assert _max_concurrent(apply_slots(picks)) <= 2


def test_harmonogram_po_wartosci_respektuje_pojemnosc():
    picks = [(0, 100, 1, 1.0), (1, 100, 1, 0.9), (2, 100, 1, 0.8), (3, 100, 1, 0.7)]
    out = schedule_by_value(picks)
    assert len(out) == 2
    assert sorted(p[3] for p in out) == [0.9, 1.0]
