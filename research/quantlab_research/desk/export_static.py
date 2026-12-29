"""Eksport statycznego REPLAYU desku → jeden plik HTML (GitHub Pages).

GitHub Pages jest statyczny, więc zamiast WebSocketów wbijamy CAŁĄ sesję
(bar po barze, decyzje, fill-e, equity) do HTML i odtwarzamy ją w JS z
kontrolkami play/pauza/prędkość — „jak na żywo", ale hostowane za darmo
i permamentnie.

Źródło danych: CCXT (publiczne OHLCV, realny rynek) z fallbackiem na dane
syntetyczne, gdy sieci nie ma (piaskownica/CI bez internetu).

    python -m quantlab_research.desk.export_static --out site/index.html
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .bars import parse_timeframe
from .dashboard import HTML
from .desk import Desk, DeskConfig
from .risk import RiskLimits
from .synthetic import generate_bars

MARKER = "window.__DESK_DATA__=null;"


def build_bars(source: str, symbol: str, timeframe: str, limit: int):
    """CCXT jeśli prosisz i działa; inaczej deterministyczne syntetyki."""
    if source == "ccxt":
        try:
            from .live import fetch_recent_bars

            bars, src = fetch_recent_bars(symbol, timeframe, limit)
            return bars, src, str(symbol)
        except Exception as exc:  # brak sieci / geo-block → fallback
            print(f"CCXT niedostępny ({exc}); fallback na dane syntetyczne")
    bars = generate_bars(n=limit, timeframe_ms=parse_timeframe(timeframe), seed=7)
    return bars, "synthetic", str(bars["symbol"][0])


def export_replay(
    out: "str | Path" = "site/index.html",
    source: str = "synthetic",
    symbol: str = "BTC/USDT",
    timeframe: str = "1m",
    limit: int = 600,
    strategy: str = "vote",
) -> Path:
    bars, src, sym = build_bars(source, symbol, timeframe, limit)
    desk = Desk(
        DeskConfig(
            symbol=sym,
            timeframe=timeframe,
            strategy=strategy,
            risk=RiskLimits(max_position_pct=0.5, max_daily_loss_pct=0.20,
                            max_drawdown_pct=0.50),
        )
    )
    desk.run(bars)
    snap = desk.snapshot(tail=limit + 50)
    snap["source"] = src  # informacja na stronie (REPLAY: syntetyczne vs CCXT)
    data = json.dumps(snap, separators=(",", ":"), ensure_ascii=False)
    # Sentinel PRZED średnikiem: powody sygnałów zawierają ';', więc
    # wyznaczamy koniec danych jawnie, a JSON.parse dostaje czysty obiekt.
    html = HTML.replace(MARKER, f"window.__DESK_DATA__={data}/*DATA-END*/;")
    if MARKER in html:
        raise RuntimeError("nie wstrzyknięto danych — marker zniknął z szablonu?")
    p = Path(out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(html, encoding="utf-8")
    m = snap["metrics"]
    print(
        f"export: {p} ({p.stat().st_size / 1e6:.2f} MB) | source={src} "
        f"bars={m['n_bars']} fills={m['n_fills']} pnl={m['total_pnl']:+.2f}"
    )
    return p


def main(argv: "list[str] | None" = None) -> int:
    p = argparse.ArgumentParser(prog="desk-export-static")
    p.add_argument("--out", default="site/index.html")
    p.add_argument("--source", default="synthetic", choices=["synthetic", "ccxt"])
    p.add_argument("--symbol", default="BTC/USDT")
    p.add_argument("--timeframe", default="1m")
    p.add_argument("--limit", type=int, default=600)
    p.add_argument("--strategy", default="vote")
    args = p.parse_args(argv)
    export_replay(
        out=args.out, source=args.source, symbol=args.symbol,
        timeframe=args.timeframe, limit=args.limit, strategy=args.strategy,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
