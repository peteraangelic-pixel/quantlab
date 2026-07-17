"""Testy ingestu tekstów FOMC i walidacji stance→zwrot (bez sieci)."""

import numpy as np
import polars as pl

from quantlab_research import fomc_texts as ft
from quantlab_research.textfeatures import EventFeatures


def test_statement_url():
    assert ft.statement_url("2024-03-20") == (
        "https://www.federalreserve.gov/newsevents/pressreleases/monetary20240320a.htm"
    )


def test_html_to_text_preferuje_article_i_ma_fallback():
    page = (
        "<html><head><style>nav{}</style></head><body><nav>menu</nav>"
        '<div id="article"><p>Recent indicators&nbsp;suggest <b>growth</b>.</p></div>'
        "<!-- /#article --><footer>stopka</footer></body></html>"
    )
    text = ft.html_to_text(page)
    assert text == "Recent indicators suggest growth ."
    assert "menu" not in text and "stopka" not in text

    # brak div#article -> cała strona bez tagów/skryptów
    fallback = ft.html_to_text("<body><script>x=1</script><p>tylko treść</p></body>")
    assert "tylko treść" in fallback and "x=1" not in fallback


def _closes(days: int, start: str = "2024-01-01") -> pl.DataFrame:
    ts = pl.datetime_range(
        pl.Series([start]).str.to_datetime("%Y-%m-%d")[0],
        pl.Series([start]).str.to_datetime("%Y-%m-%d")[0] + pl.duration(days=days - 1),
        interval="1d",
        eager=True,
    )
    return pl.DataFrame({"date": ts.dt.date(), "close": [2000.0 + i for i in range(days)]})


def test_event_forward_returns_baza_przed_zdarzeniem():
    closes = _closes(10)  # 2024-01-01..10, close 2000..2009
    # zdarzenie 2024-01-05: baza = zamknięcie 01-04 (2003), h1 = 01-05 (2004)
    rets = ft.event_forward_returns(closes, ["2024-01-05"], horizon_days=1)
    expected = float(np.log(2004.0 / 2003.0) * 100.0)
    assert abs(rets["2024-01-05"] - expected) < 1e-12
    # zdarzenie sprzed danych — pomijane, nie wybucha
    assert ft.event_forward_returns(closes, ["2023-12-01"], 1) == {}


def _feats(stances: list[float]) -> dict[str, EventFeatures]:
    return {
        f"2024-{i // 28 + 1:02d}-{i % 28 + 1:02d}": EventFeatures(s, 0.0, 0.0, "keyword")
        for i, s in enumerate(stances)
    }


def test_stance_validation_wykrywa_antykorelacje():
    rng = np.random.default_rng(3)
    stances = list(rng.normal(0, 1, 24))
    feats = _feats(stances)
    # zwroty = -stance + szum -> silna korelacja ujemna
    returns = {k: -f.stance + rng.normal(0, 0.1) for k, f in feats.items()}
    out = ft.stance_validation(feats, returns, n_perm=500)
    assert out["n"] == 24
    assert out["corr"] < -0.9
    assert out["perm_pctl"] <= 1.0  # prawdziwa corr na dole rozkładu null
    assert out["sign_hit_rate"] > 0.9


def test_stance_validation_na_szumie_nie_raportuje_edge():
    rng = np.random.default_rng(5)
    feats = _feats(list(rng.normal(0, 1, 24)))
    returns = {k: float(rng.normal(0, 1)) for k in feats}
    out = ft.stance_validation(feats, returns, n_perm=500)
    assert 2.0 < out["perm_pctl"] < 98.0  # w brzuchu rozkładu null


def test_stance_validation_za_malo_danych():
    feats = _feats([1.0, -1.0])
    out = ft.stance_validation(feats, {k: 0.1 for k in feats})
    assert np.isnan(out["corr"]) and out["n"] == 2
