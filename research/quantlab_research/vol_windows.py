"""Okna zmienności per instrument (Eksperyment 7 → kod produkcyjny).

Empiryka (arena/WYNIKI_OKNA_RUCHOW.md, 7 symboli, H1, ostatni rok): duże
ruchy (|log-ret| > 4σ) skupiają się w oknie makro USA 12–15 UTC 2–3× ponad
losowość U WSZYSTKICH symboli; każdy rynek ma też własny drugi metronom.
Wszystkie okna to KALENDARZE — czas znany ex ante. **Żadne okno nie mówi
NIC o kierunku** (DECISIONS.md → „metronom zmienności"). Zastosowania:

- cecha reżimowa `in_vol_window` (add_vol_window_feature) do modeli,
- blackout / forced-flat per instrument (mask / expr),
- model kosztów zależny od okna: spread w oknach eksploduje, więc koszt
  wejścia trzeba szacować z profilu godzinowego (spread_profile), nie ze
  średniej całodobowej.

Godziny/dni tygodnia w UTC; dni w ISO (1=pon … 7=niedz).
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import polars as pl

#: Okno makro USA — wspólny metronom wszystkich klas aktywów.
#: Baza losowa 4/24 = 16.7%; udział dużych ruchów 30–56% (Eksp. 7).
US_MACRO_HOURS = frozenset({12, 13, 14, 15})


@dataclass(frozen=True)
class VolWindow:
    """Okno podwyższonej zmienności: godziny UTC (+ opcjonalnie dni ISO)."""

    label: str
    hours: frozenset[int]
    weekdays: frozenset[int] | None = None  # None = każdy dzień


US_MACRO = VolWindow("us_macro", US_MACRO_HOURS)

#: Kalendarz per instrument: makro USA dla wszystkich + własne metronomy.
WINDOWS: dict[str, tuple[VolWindow, ...]] = {
    "XAUUSD": (US_MACRO,),
    "EURUSD": (US_MACRO,),
    # Jen: sesja Tokio / decyzje BoJ (5 dużych ruchów o 07:00 w Eksp. 7).
    "USDJPY": (US_MACRO, VolWindow("tokyo", frozenset({7}))),
    # Indeksy: ogon 19–21 UTC (zamknięcie kasowe USA / po-godzinach).
    "US500": (US_MACRO, VolWindow("us_close", frozenset({19, 20, 21}))),
    "NAS100": (US_MACRO, VolWindow("us_close", frozenset({19, 20, 21}))),
    # Ropa: niedzielne otwarcie tygodnia po weekendzie OPEC+/geopolityki
    # (8 z 10 ruchów o 22:00 wypadło w niedzielę).
    "XTIUSD": (US_MACRO, VolWindow("oil_sunday_open", frozenset({22, 23}), frozenset({7}))),
    # BTC: wtórny metronom azjatycki 01–02 UTC.
    "BTCUSD": (US_MACRO, VolWindow("asia", frozenset({1, 2}))),
}


def windows_for(symbol: str) -> tuple[VolWindow, ...]:
    """Okna dla symbolu; nieznany symbol dostaje bezpieczne minimum
    (samo makro USA — metronom uniwersalny międzyrynkowo)."""
    return WINDOWS.get(symbol.upper(), (US_MACRO,))


def mask(index: pd.DatetimeIndex, symbol: str) -> pd.Series:
    """Maska bool po `index` (UTC, tz-aware): True wewnątrz któregokolwiek
    okna symbolu. Interfejs zgodny z events.blackout_mask — do forced-flat
    / blackoutu i cech reżimowych w kodzie pandasowym."""
    if index.tz is None:
        raise ValueError("index musi być timezone-aware (UTC)")
    out = pd.Series(False, index=index)
    hours = index.hour
    isoweekday = index.dayofweek + 1  # pandas: pon=0 → ISO: pon=1
    for w in windows_for(symbol):
        m = pd.Series(hours.isin(list(w.hours)), index=index)
        if w.weekdays is not None:
            m &= pd.Series(isoweekday.isin(list(w.weekdays)), index=index)
        out |= m
    return out


def expr(symbol: str, ts_col: str = "ts") -> pl.Expr:
    """Polarsowy odpowiednik mask(): wyrażenie bool nad kolumną datetime
    `ts_col` — do lazy/wektorowych pipeline'ów na barach jednego symbolu."""
    hour = pl.col(ts_col).dt.hour()
    weekday = pl.col(ts_col).dt.weekday()  # ISO: pon=1 … niedz=7
    e = pl.lit(False)
    for w in windows_for(symbol):
        m = hour.is_in(sorted(w.hours))
        if w.weekdays is not None:
            m = m & weekday.is_in(sorted(w.weekdays))
        e = e | m
    return e


def add_vol_window_feature(bars: pl.DataFrame, ts_col: str = "ts") -> pl.DataFrame:
    """Dodaje cechę reżimową `in_vol_window` (0/1) per symbol. Czas znany
    ex ante — zero lookahead z konstrukcji."""
    feature = pl.lit(False)
    for symbol in bars["symbol"].unique().to_list():
        feature = pl.when(pl.col("symbol") == symbol).then(expr(symbol, ts_col)).otherwise(feature)
    return bars.with_columns(feature.cast(pl.Int8).alias("in_vol_window"))


# --- Weryfikacja empiryczna na własnych tickach (model kosztów) ---------


def spread_profile(ticks: pl.DataFrame) -> pl.DataFrame:
    """Profil per symbol × godzina UTC: mediana/p95 spreadu i tempo ticków.
    To jest wsad do modelu kosztów zależnego od okna — koszt wejścia w oknie
    szacujemy z jego godzin, nie ze średniej całodobowej."""
    return (
        ticks.filter(pl.col("bid").is_not_null() & pl.col("ask").is_not_null())
        .with_columns(
            hour=pl.from_epoch("recv_ts_ms", time_unit="ms").dt.hour(),
            spread=pl.col("ask") - pl.col("bid"),
        )
        .group_by("symbol", "hour")
        .agg(
            spread_med=pl.col("spread").median(),
            spread_p95=pl.col("spread").quantile(0.95),
            n_ticks=pl.len(),
        )
        .sort("symbol", "hour")
    )


def window_vs_rest(profile: pl.DataFrame) -> pl.DataFrame:
    """Porównanie okno vs reszta doby per symbol (ważone liczbą ticków):
    ratio > 1 znaczy „w oknie drożej/gęściej”. Uwaga: profil godzinowy nie
    zna dni tygodnia, więc okna czysto weekendowe (ropa niedziela) wymagają
    dłuższej próbki i oceny ręcznej."""
    rows = []
    for symbol in profile["symbol"].unique().to_list():
        sub = profile.filter(pl.col("symbol") == symbol)
        hours = set()
        for w in windows_for(symbol):
            if w.weekdays is None:
                hours |= w.hours
        inside = sub.filter(pl.col("hour").is_in(sorted(hours)))
        outside = sub.filter(~pl.col("hour").is_in(sorted(hours)))
        if inside.is_empty() or outside.is_empty():
            continue

        def wmed(part: pl.DataFrame, col: str) -> float:
            total = part["n_ticks"].sum()
            return float((part[col] * part["n_ticks"]).sum() / total) if total else float("nan")

        def rate(part: pl.DataFrame) -> float:
            return float(part["n_ticks"].sum() / max(len(part), 1))

        spread_in, spread_out = wmed(inside, "spread_med"), wmed(outside, "spread_med")
        p95_in, p95_out = wmed(inside, "spread_p95"), wmed(outside, "spread_p95")
        rows.append(
            {
                "symbol": symbol,
                "spread_med_in": spread_in,
                "spread_med_out": spread_out,
                "spread_ratio": spread_in / spread_out if spread_out else float("nan"),
                "spread_p95_ratio": p95_in / p95_out if p95_out else float("nan"),
                "tickrate_ratio": rate(inside) / rate(outside) if rate(outside) else float("nan"),
                "n_ticks_in": int(inside["n_ticks"].sum()),
                "n_ticks_out": int(outside["n_ticks"].sum()),
            }
        )
    return pl.DataFrame(rows)


def main(argv: list[str] | None = None) -> int:
    """CLI: `python -m quantlab_research.vol_windows <katalog ticków>` —
    raport okno-vs-reszta + linia JSON gotowa do research/experiments.jsonl."""
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print("użycie: python -m quantlab_research.vol_windows <katalog ticków>")
        return 2
    tick_dir = Path(args[0])
    files = sorted(tick_dir.glob("*.parquet"))
    if not files:
        print(f"brak plików parquet w {tick_dir}")
        return 2
    ticks = pl.concat([pl.read_parquet(f) for f in files], how="vertical_relaxed")
    profile = spread_profile(ticks)
    cmp = window_vs_rest(profile).sort("symbol")

    print("=== OKNA ZMIENNOŚCI vs RESZTA DOBY (spread/tempo, ważone tickami) ===")
    with pl.Config(tbl_rows=-1, float_precision=5):
        print(cmp)
    print(
        "\nUwaga: EURUSD na tym demo ma spread ~0 (nie licz z niego kosztów);"
        "\nokna weekendowe (ropa niedziela 22) wymagają próbki > 1 tygodnia."
    )
    print("\n--- linia do research/experiments.jsonl ---")
    print(json.dumps({"kind": "vol_windows_spread_check", "results": cmp.to_dicts()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
