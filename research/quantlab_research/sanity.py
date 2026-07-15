"""Dashboard sanity nagranych ticków (Warstwa 1) — uruchamiaj po sesji
nagrywania albo z crona.

Trzy grupy kontroli:

1. Pokrycie i luki — ile ticków per symbol, największe przerwy czasowe,
   brakujące pliki godzinowe (recorder rotuje co godzinę).
2. Spread — mediana i ogon (p95); absurdalny spread = zła kwota surowa
   albo dziura w książce.
3. Zdrowie zegara — mediana (recv_ts - event_ts) per godzina oraz tempo
   dryfu z dopasowania liniowego. event_ts to SendingTime brokera (FIX),
   recv_ts to nasz zegar; systematyczne, rosnące co do modułu przesunięcie
   oznacza dryfujący zegar lokalny (patrz ops/README.md — usługa NTP).

CLI: `python -m quantlab_research.sanity [katalog_danych]`. Kod wyjścia
!= 0, gdy wykryto problem (nadaje się do bramki w crona/CI nagrywania).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import polars as pl

# Próg luki (s), powyżej którego przerwę uznajemy za podejrzaną. Rynki FX/
# metale mają mikroprzerwy w płynności; realne dziury to raczej >30 s przy
# aktywnej sesji. Weekend/przerwa dobowa to osobna kategoria — nie flagujemy
# przerw dłuższych niż WEEKEND_GAP_S (spodziewane zamknięcie rynku).
GAP_WARN_S = 30.0
WEEKEND_GAP_S = 3600.0

# Próg zdrowia zegara: |mediana offsetu| powyżej tego (ms) to ostrzeżenie.
CLOCK_WARN_MS = 500.0
# Tempo dryfu (ms/h) powyżej tego to ostrzeżenie — zegar bez podtrzymania.
CLOCK_DRIFT_WARN_MS_PER_H = 30.0


@dataclass
class Issue:
    """Pojedyncze wykryte odchylenie (symbol albo 'clock')."""

    severity: str  # "warn" | "error"
    scope: str
    message: str


def load_ticks(
    data_dir: str | Path = "../data/ticks", include_partial: bool = False
) -> pl.DataFrame:
    """Wczytuje pliki parquet z tickami i sortuje po recv_ts_ms.

    include_partial=True dokłada otwarty plik .partial bieżącej godziny (bez
    footera — czytelny tylko jeśli recorder go dopisał; przy błędzie pomijamy).
    """
    data_dir = Path(data_dir)
    files = sorted(data_dir.glob("ticks-*.parquet"))
    frames = [pl.read_parquet(f) for f in files]
    if include_partial:
        for p in sorted(data_dir.glob("ticks-*.parquet.partial")):
            try:
                frames.append(pl.read_parquet(p))
            except Exception:  # noqa: BLE001 — plik bez footera bywa nieczytelny
                pass
    if not frames:
        raise FileNotFoundError(f"brak plików ticks-*.parquet w {data_dir}")
    return pl.concat(frames, how="vertical").sort("recv_ts_ms")


def coverage_report(df: pl.DataFrame) -> pl.DataFrame:
    """Per symbol: liczba ticków, mediana/p95 spreadu, największa luka,
    zakres czasu, liczba pełnych godzin z danymi."""
    return (
        df.filter(pl.col("bid").is_not_null() & pl.col("ask").is_not_null())
        .with_columns(
            spread=(pl.col("ask") - pl.col("bid")),
            gap_ms=pl.col("recv_ts_ms").diff().over("symbol"),
            hour=(pl.col("recv_ts_ms") // 3_600_000),
        )
        .group_by("symbol")
        .agg(
            n_ticks=pl.len(),
            spread_median=pl.col("spread").median(),
            spread_p95=pl.col("spread").quantile(0.95),
            max_gap_s=(pl.col("gap_ms").max() / 1000.0),
            n_gaps_over_warn=(pl.col("gap_ms") > GAP_WARN_S * 1000).sum(),
            hours_covered=pl.col("hour").n_unique(),
            first_ts=pl.col("recv_ts_ms").min(),
            last_ts=pl.col("recv_ts_ms").max(),
        )
        .sort("symbol")
    )


def clock_report(df: pl.DataFrame) -> pl.DataFrame:
    """Mediana (recv_ts - event_ts) w ms per godzina kalendarzowa.

    Kolumny: hour_utc (epoch godzin), offset_ms, n. Ujemny offset = nasz
    recv wyprzedza event brokera (nasz zegar spóźniony względem brokera)."""
    return (
        df.filter(pl.col("event_ts_ms").is_not_null())
        .with_columns(
            hour_utc=(pl.col("recv_ts_ms") // 3_600_000),
            offset_ms=(pl.col("recv_ts_ms") - pl.col("event_ts_ms")),
        )
        .group_by("hour_utc")
        .agg(
            offset_ms=pl.col("offset_ms").median(),
            n=pl.len(),
        )
        .sort("hour_utc")
    )


def clock_drift_ms_per_hour(clock: pl.DataFrame) -> float | None:
    """Nachylenie liniowe offset_ms(godzina) — tempo dryfu w ms/h.

    Liczone od globalnego maksimum offsetu (moment ostatniej synchronizacji,
    gdy offset najbliżej zera) do końca, żeby skok korekcyjny nie zaniżał
    nachylenia. Zwraca None dla <3 punktów."""
    if len(clock) < 3:
        return None
    hours = clock["hour_utc"].to_list()
    offs = clock["offset_ms"].to_list()
    i0 = max(range(len(offs)), key=lambda i: offs[i])
    xs = [h - hours[i0] for h in hours[i0:]]
    ys = offs[i0:]
    if len(xs) < 3:
        return None
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs)
    if denom == 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom
    return slope


def find_issues(coverage: pl.DataFrame, clock: pl.DataFrame) -> list[Issue]:
    """Zbiera ostrzeżenia/błędy z raportów pokrycia i zegara."""
    issues: list[Issue] = []
    for row in coverage.iter_rows(named=True):
        sym = row["symbol"]
        # Luka między GAP_WARN a WEEKEND_GAP to podejrzana dziura w danych;
        # dłuższa to spodziewane zamknięcie rynku — nie flagujemy.
        gap = row["max_gap_s"]
        if gap is not None and GAP_WARN_S < gap < WEEKEND_GAP_S:
            issues.append(
                Issue(
                    "warn",
                    sym,
                    f"największa luka {gap:.0f} s (>{GAP_WARN_S:.0f} s) "
                    "przy otwartym rynku — możliwe utracone ticki",
                )
            )
        if row["spread_median"] is not None and row["spread_median"] <= 0:
            issues.append(
                Issue("error", sym, "mediana spreadu <= 0 — zła cena surowa")
            )

    offset_now = clock["offset_ms"].to_list()[-1] if len(clock) else None
    if offset_now is not None and abs(offset_now) > CLOCK_WARN_MS:
        issues.append(
            Issue(
                "warn",
                "clock",
                f"ostatni offset zegara {offset_now:.0f} ms "
                f"(|.|>{CLOCK_WARN_MS:.0f} ms) — sprawdź synchronizację NTP",
            )
        )
    drift = clock_drift_ms_per_hour(clock)
    if drift is not None and abs(drift) > CLOCK_DRIFT_WARN_MS_PER_H:
        issues.append(
            Issue(
                "warn",
                "clock",
                f"dryf zegara {drift:.0f} ms/h ({drift * 24 / 1000:.1f} s/dobę) "
                "— zegar bez podtrzymania, włącz usługę NTP (ops/README.md)",
            )
        )
    return issues


def _fmt_ts(ms: int) -> str:
    import datetime as dt

    return dt.datetime.fromtimestamp(ms / 1000, dt.UTC).strftime("%m-%d %H:%M:%S")


def format_report(
    coverage: pl.DataFrame, clock: pl.DataFrame, issues: list[Issue]
) -> str:
    """Czytelny raport tekstowy (bez zależności od reprezentacji polars)."""
    lines: list[str] = []
    lines.append("=== POKRYCIE / SPREAD ===")
    lines.append(
        f"{'symbol':8} {'n_ticks':>9} {'spread_med':>11} {'spread_p95':>11} "
        f"{'max_gap_s':>10} {'godz':>5}  zakres UTC"
    )
    def _num(v: float | None, width: int, prec: int) -> str:
        return f"{v:>{width}.{prec}f}" if v is not None else f"{'—':>{width}}"

    for r in coverage.iter_rows(named=True):
        lines.append(
            f"{r['symbol']:8} {r['n_ticks']:>9} {_num(r['spread_median'], 11, 5)} "
            f"{_num(r['spread_p95'], 11, 5)} {_num(r['max_gap_s'], 10, 1)} "
            f"{r['hours_covered']:>5}  {_fmt_ts(r['first_ts'])} -> {_fmt_ts(r['last_ts'])}"
        )

    lines.append("")
    lines.append("=== ZDROWIE ZEGARA (mediana recv-event per godzina) ===")
    drift = clock_drift_ms_per_hour(clock)
    for r in clock.iter_rows(named=True):
        lines.append(
            f"  {_fmt_ts(r['hour_utc'] * 3_600_000)[:11]}  "
            f"offset {r['offset_ms']:>8.0f} ms   n={r['n']}"
        )
    if drift is not None:
        lines.append(
            f"  -> dryf {drift:.1f} ms/h  ({drift * 24 / 1000:.2f} s/dobę)"
        )

    lines.append("")
    lines.append("=== PROBLEMY ===")
    if not issues:
        lines.append("  brak — dane wyglądają zdrowo")
    else:
        for it in issues:
            tag = "BŁĄD " if it.severity == "error" else "OSTRZ"
            lines.append(f"  [{tag}] {it.scope}: {it.message}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    data_dir = argv[0] if argv else "data/ticks"
    df = load_ticks(data_dir)
    coverage = coverage_report(df)
    clock = clock_report(df)
    issues = find_issues(coverage, clock)
    print(format_report(coverage, clock, issues))
    # Kod wyjścia: 2 gdy błąd, 1 gdy tylko ostrzeżenia, 0 gdy czysto.
    if any(i.severity == "error" for i in issues):
        return 2
    if issues:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
