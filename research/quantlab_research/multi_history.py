"""Historia H1 wielu symboli z Dukascopy (bid) — długa próba bez KYC.

Dane dostarczone lokalnie (research/data/history/, format epoch-ms
`timestamp,open,high,low,close`, ten sam co gold w history.py). Nazwy plików
w konwencji Dukascopy; mapujemy je na NASZE kanoniczne symbole (te same, co
w recorderze live), żeby historia i nagrania łączyły się po nazwie:

  EURUSD, USDJPY  — FX
  XTIUSD          <- lightcmdusd (WTI, LIGHT.CMD/USD) — nasz symbol ropy
  US500           <- usa500idxusd (S&P 500)
  NAS100          <- usatechidxusd (Nasdaq 100)
  BTCUSD          — krypto (od 2018)

Provenance i kontrola jakości pobrania: research/data/history/
download_manifest.txt (0 duplikatów/kroków wstecz/nie-godzinnych u źródła).

Cena BID (jak gold) — spread historyczny nie istnieje w tym źródle; do badań
kosztowych służą WYŁĄCZNIE własne nagrania recordera.
"""

from __future__ import annotations

from pathlib import Path

import polars as pl

from quantlab_research.history import load_dukascopy_h1

HISTORY_DIR = Path(__file__).resolve().parent.parent / "data" / "history"

# Kanoniczny symbol -> prefiks nazwy pliku Dukascopy (glob po prefiksie, żeby
# przetrwać zmianę zakresu dat w nazwie przy przyszłym re-downloadzie).
SYMBOL_FILE_PREFIX: dict[str, str] = {
    "EURUSD": "eurusd",
    "USDJPY": "usdjpy",
    "XTIUSD": "lightcmdusd",
    "US500": "usa500idxusd",
    "NAS100": "usatechidxusd",
    "BTCUSD": "btcusd",
}


def _resolve_file(symbol: str, data_dir: Path) -> Path:
    prefix = SYMBOL_FILE_PREFIX.get(symbol.upper())
    if prefix is None:
        raise KeyError(
            f"nieznany symbol {symbol!r}; dostępne: {sorted(SYMBOL_FILE_PREFIX)}"
        )
    matches = sorted(data_dir.glob(f"{prefix}_h1_bid_*.csv"))
    if not matches:
        raise FileNotFoundError(
            f"brak pliku {prefix}_h1_bid_*.csv w {data_dir} (symbol {symbol})"
        )
    return matches[-1]  # najnowszy zakres, jeśli jest kilka


def load_symbol(
    symbol: str,
    data_dir: str | Path = HISTORY_DIR,
    drop_flat: bool = True,
) -> pl.DataFrame:
    """Bary H1 (bid) jednego symbolu: ts_ms (początek bara, UTC) + OHLC.
    drop_flat usuwa bary o==h==l==c (weekendy/martwe godziny)."""
    return load_dukascopy_h1(_resolve_file(symbol, Path(data_dir)), drop_flat=drop_flat)


def available_symbols(data_dir: str | Path = HISTORY_DIR) -> list[str]:
    """Symbole, dla których jest plik w data_dir (posortowane)."""
    data_dir = Path(data_dir)
    out = []
    for sym, prefix in SYMBOL_FILE_PREFIX.items():
        if any(data_dir.glob(f"{prefix}_h1_bid_*.csv")):
            out.append(sym)
    return sorted(out)


def load_all(
    data_dir: str | Path = HISTORY_DIR,
    drop_flat: bool = True,
) -> dict[str, pl.DataFrame]:
    """Wszystkie dostępne symbole -> {symbol: DataFrame H1}."""
    data_dir = Path(data_dir)
    return {
        sym: load_symbol(sym, data_dir=data_dir, drop_flat=drop_flat)
        for sym in available_symbols(data_dir)
    }


def summary(data_dir: str | Path = HISTORY_DIR) -> pl.DataFrame:
    """Podsumowanie per symbol: liczba barów, zakres dat, roczna zmienność
    log-zwrotów H1 (annualizowana √(24*252)), min/max ceny zamknięcia."""
    import math

    rows = []
    for sym, df in load_all(data_dir).items():
        logret = (
            df.select(r=(pl.col("close") / pl.col("close").shift(1)).log())
            .drop_nulls()["r"]
        )
        ann_vol = float(logret.std() or 0.0) * math.sqrt(24 * 252)
        rows.append(
            {
                "symbol": sym,
                "n_bars": len(df),
                "first_ms": df["ts_ms"].min(),
                "last_ms": df["ts_ms"].max(),
                "close_min": float(df["close"].min()),
                "close_max": float(df["close"].max()),
                "ann_vol_pct": round(ann_vol * 100, 1),
            }
        )
    return pl.DataFrame(rows).sort("symbol")


def _fmt_day(ms: int) -> str:
    import datetime as dt

    return dt.datetime.fromtimestamp(ms / 1000, dt.UTC).strftime("%Y-%m-%d")


def main() -> int:
    s = summary()
    print(f"{'symbol':8} {'n_bars':>8} {'od':>12} {'do':>12} "
          f"{'close_min':>12} {'close_max':>12} {'ann_vol%':>9}")
    for r in s.iter_rows(named=True):
        print(
            f"{r['symbol']:8} {r['n_bars']:>8} {_fmt_day(r['first_ms']):>12} "
            f"{_fmt_day(r['last_ms']):>12} {r['close_min']:>12.3f} "
            f"{r['close_max']:>12.3f} {r['ann_vol_pct']:>9.1f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
