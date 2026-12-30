"""Testy pipeline'u cech: agregacja barów, no-lookahead cech,
wykonywalność etykiety, embargo walk-forward."""

import math

import polars as pl
import pytest

from quantlab_research.features import add_features, add_label, build_dataset, make_bars
from quantlab_research.walkforward import walk_forward


def make_ticks(n: int, symbol: str = "T", step_ms: int = 250) -> pl.DataFrame:
    # Deterministyczny przebieg: mid dryfuje zygzakiem, spread pulsuje.
    rows = []
    for i in range(n):
        mid = 100.0 + 0.01 * (i % 50) + 0.001 * i
        half = 0.01 + 0.005 * (i % 3)
        rows.append(
            {
                "recv_ts_ms": 1_700_000_000_000 + i * step_ms,
                "symbol": symbol,
                "bid": mid - half,
                "ask": mid + half,
            }
        )
    return pl.DataFrame(rows)


def test_bars_aggregation():
    # 4 ticki co 250 ms = 1 bar sekundowy o znanych wartościach.
    ticks = make_ticks(4)
    bars = make_bars(ticks, "1s")
    assert len(bars) == 1
    row = bars.row(0, named=True)
    assert row["n_ticks"] == 4
    assert row["bid_last"] == ticks["bid"][-1]
    assert row["ask_last"] == ticks["ask"][-1]
    mids = (ticks["bid"] + ticks["ask"]) / 2
    assert row["mid_high"] == pytest.approx(mids.max())
    assert row["mid_low"] == pytest.approx(mids.min())


def test_features_have_no_lookahead():
    # KLUCZOWY TEST: cechy barów sprzed cięcia muszą być IDENTYCZNE,
    # gdy usuniemy całą przyszłość. Każdy przeciek (shift(-k) itp.)
    # natychmiast go obali.
    full = add_features(make_bars(make_ticks(3_000)))
    cut_ts = full["ts"][len(full) // 2]
    truncated_ticks = make_ticks(3_000).filter(
        pl.from_epoch("recv_ts_ms", time_unit="ms") <= cut_ts
    )
    part = add_features(make_bars(truncated_ticks))
    # Ostatni bar obciętego zbioru może być niepełny (cięcie w środku
    # bara) — to artefakt brzegowy, nie przeciek; porównujemy resztę.
    part = part.head(len(part) - 1)
    joined = part.join(full, on=["symbol", "ts"], suffix="_full")
    for col in part.columns:
        if col in ("symbol", "ts"):
            continue
        a, b = joined[col], joined[f"{col}_full"]
        both = a.is_not_null() & b.is_not_null()
        assert (
            (a.filter(both) - b.filter(both)).abs().max() or 0.0
        ) < 1e-12, f"przeciek przyszłości w cesze {col}"
        assert (a.is_null() == b.is_null()).all(), f"rozjazd nulli w {col}"


def test_label_is_executable_and_future_only():
    bars = make_bars(make_ticks(40))  # 10 barów
    labeled = add_label(bars, horizon=1)
    # label_long[t] = log(bid[t+1]) - log(ask[t]) — kupno po ask, wyjście po bid.
    expected = math.log(bars["bid_last"][1]) - math.log(bars["ask_last"][0])
    assert labeled["label_long"][0] == pytest.approx(expected)
    # Końcówka horyzontu nie zna przyszłości.
    assert labeled["label_long"][-1] is None
    # Etykieta wlicza spread: przy stałym mid long i short są ujemne.
    flat = pl.DataFrame(
        {
            "recv_ts_ms": [0, 1000, 2000],
            "symbol": ["T"] * 3,
            "bid": [99.99] * 3,
            "ask": [100.01] * 3,
        }
    )
    fl = add_label(make_bars(flat), horizon=1)
    assert fl["label_long"][0] < 0
    assert fl["label_short"][0] < 0


def test_build_dataset_drops_warmup_and_tail():
    df = build_dataset(make_ticks(3_000), "T", horizon=5, windows=(5, 10))
    assert len(df) > 0
    for col in df.columns:
        assert df[col].null_count() == 0


def test_walk_forward_embargo():
    folds = walk_forward(1000, train_size=300, test_size=100, embargo=30)
    assert folds, "brak foldów"
    for f in folds:
        # przerwa między treningiem a testem >= embargo
        assert f.test.start - f.train.stop >= 30
        # chronologia: test zawsze po treningu
        assert f.train.stop <= f.test.start
        assert f.test.stop <= 1000
    # foldy przesuwają się o test_size
    assert folds[1].train.start - folds[0].train.start == 100


def test_walk_forward_too_little_data():
    assert walk_forward(100, train_size=300, test_size=100, embargo=30) == []
