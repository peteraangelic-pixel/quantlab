"""Parytet porcjowanej symulacji wyjscia z oryginalem + sanity DSR.

Zasada projektu (DECISIONS.md, port Pythona->Rusta): port musi dawac
IDENTYCZNE wypelnienia na tych samych danych, inaczej "zysk" strategii moze
byc bugiem symulatora. `sim_R_chunked` jest takim portem `sim_R` — rozni sie
tylko tym, ze przechodzi tiki porcjami z wczesnym wyjsciem.
"""

import numpy as np
import pytest

from quantlab_research.smc_dsr import sim_R_chunked
from quantlab_research.smc_tick_control import sim_R


def _serie(seed: int, n: int = 3000, start: float = 2000.0):
    rng = np.random.default_rng(seed)
    mid = start + rng.normal(0, 0.5, n).cumsum()
    spread = 0.2
    return mid - spread / 2, mid + spread / 2


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize("side", (1, -1))
def test_porcjowanie_daje_identyczny_R(seed, side):
    bid, ask = _serie(seed)
    av = 3.0
    entry = float(ask[0] if side > 0 else bid[0])
    ref = sim_R(side, entry, av, 0, len(bid), bid, ask)
    # porcja mniejsza niz seria => wiele przejsc, stan musi sie przeniesc
    got = sim_R_chunked(side, entry, av, 0, len(bid), bid, ask, chunk=137)
    assert ref is not None and got is not None
    assert got == pytest.approx(ref, rel=0, abs=1e-12)


@pytest.mark.parametrize("chunk", (1, 7, 999, 10**6))
def test_wynik_niezalezny_od_rozmiaru_porcji(chunk):
    bid, ask = _serie(42)
    r0 = sim_R_chunked(1, float(ask[0]), 3.0, 0, len(bid), bid, ask, chunk=10**9)
    r1 = sim_R_chunked(1, float(ask[0]), 3.0, 0, len(bid), bid, ask, chunk=chunk)
    assert r1 == pytest.approx(r0, rel=0, abs=1e-12)


def test_trailing_pamieta_szczyt_z_poprzedniej_porcji():
    """Cena rosnie ponad prog BE, potem zawraca — stop musi byc podciagniety.

    Gdyby porcjowanie gubilo `peak`, trailing zresetowalby sie i pozycja
    zamknelaby sie dopiero na stopie startowym (R mocno ujemne)."""
    n = 600
    up = np.linspace(2000.0, 2200.0, n // 2)
    down = np.linspace(2200.0, 1900.0, n - n // 2)
    mid = np.concatenate([up, down])
    bid, ask = mid - 0.1, mid + 0.1
    r_small = sim_R_chunked(1, 2000.0, 3.0, 0, n, bid, ask, chunk=13)
    r_big = sim_R_chunked(1, 2000.0, 3.0, 0, n, bid, ask, chunk=10**9)
    assert r_small == pytest.approx(r_big, rel=0, abs=1e-12)
    assert r_small > 0, "wyjscie po trailingu z zyskiem, nie na stopie startowym"


def test_pusta_seria_daje_none():
    bid, ask = _serie(1, n=10)
    assert sim_R_chunked(1, 2000.0, 3.0, 5, 5, bid, ask) is None
