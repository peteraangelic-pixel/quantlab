"""Testy harnessu re-selekcji: foldy walk-forward, selekcja niesie informację
przy trwałej przewadze, a przy szumie — nie."""

import numpy as np

from quantlab_research.reselection import (
    _rank_corr,
    run_reselection,
    walk_forward_folds,
)


def test_foldy_z_embargiem():
    folds = walk_forward_folds(
        n_periods=100, is_window=40, oos_window=10, step=10, embargo=5
    )
    f0 = folds[0]
    assert f0.is_slice == slice(0, 40)
    assert f0.oos_slice == slice(45, 55)  # +embargo 5
    # kolejny fold przesunięty o step=10
    assert folds[1].is_slice == slice(10, 50)


def test_foldy_za_krotka_probka():
    assert walk_forward_folds(30, is_window=40, oos_window=10) == []


def test_rank_corr_skrajne():
    a = np.array([1.0, 2, 3, 4, 5])
    assert abs(_rank_corr(a, a) - 1.0) < 1e-9
    assert abs(_rank_corr(a, a[::-1]) + 1.0) < 1e-9


def test_selekcja_niesie_informacje_przy_trwalej_przewadze():
    # 60 strategii szumu + kilka z trwałym dodatnim dryfem. Ranking IS powinien
    # wyłapać te dobre i bić kontrolę losową na OOS.
    rng = np.random.default_rng(0)
    t, n = 600, 60
    mat = rng.standard_normal((t, n)) * 0.01
    good = [0, 1, 2, 3, 4]
    mat[:, good] += 0.006  # stały edge we wszystkich okresach
    res = run_reselection(
        mat, is_window=200, oos_window=50, n_select=5, embargo=0
    )
    assert res.n_folds >= 3
    assert res.is_oos_rank_corr > 0.1  # rang IS przewiduje rang OOS
    assert res.selected_beats_random
    assert res.oos_sharpe_selected > res.oos_sharpe_all


def test_szum_selekcja_nie_niesie_informacji():
    rng = np.random.default_rng(7)
    t, n = 600, 80
    mat = rng.standard_normal((t, n)) * 0.01  # czysty szum, żaden edge
    res = run_reselection(
        mat, is_window=200, oos_window=50, n_select=20, embargo=0
    )
    # rang IS↔OOS bliski zera; DSR spuli selekcji niski (brak realnej przewagi)
    assert abs(res.is_oos_rank_corr) < 0.2
    assert res.deflated_sharpe < 0.9


def test_returns_musi_byc_2d():
    import pytest

    with pytest.raises(ValueError, match="2D"):
        run_reselection(np.zeros(100), is_window=40, oos_window=10)
