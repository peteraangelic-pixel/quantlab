"""Live: publiczne dane z giełd przez CCXT → raport desku.

Rola „CCXT" z posta: jednolity dostęp do giełd, TYLKO ODCZYT (publiczne
OHLCV, bez kluczy API). Uruchamiane w GitHub Actions cronie (rola
„Prefect" = harmonogram + retry), wynik = artefakty: JSON + raport HTML.

    python -m quantlab_research.desk.live --symbol BTC/USDT --limit 1500 \
        --strategy vote --out-dir out/live
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from .bars import parse_timeframe
from .desk import Desk, DeskConfig
from .report import generate_html_report
from .risk import RiskLimits
from .synthetic import generate_bars

DEFAULT_EXCHANGES = ("binance", "bybit", "okx", "gate", "kucoin")


def _ohlcv_to_bars(ohlcv: list, symbol: str) -> pl.DataFrame:
    rows = [
        {
            "ts_ms": int(t),
            "symbol": symbol,
            "open": float(o),
            "high": float(h),
            "low": float(low),
            "close": float(c),
            "volume": float(v),
        }
        for t, o, h, low, c, v in ohlcv
    ]
    return pl.DataFrame(rows).sort("ts_ms")


def fetch_recent_bars(
    symbol: str = "BTC/USDT",
    timeframe: str = "1m",
    limit: int = 1500,
    exchanges: "tuple[str, ...] | None" = None,
) -> "tuple[pl.DataFrame, str]":
    """Publiczne OHLCV z pierwszej działającej giełdy (bez kluczy API)."""
    import ccxt

    last_err: Exception | None = None
    for name in exchanges or DEFAULT_EXCHANGES:
        try:
            ex = getattr(ccxt, name)({"enableRateLimit": True})
            ohlcv = ex.fetch_ohlcv(symbol, timeframe, limit=limit)
            if not ohlcv:
                raise RuntimeError(f"{name}: pusta odpowiedź")
            return _ohlcv_to_bars(ohlcv, symbol), name
        except Exception as exc:  # giełda padła/geo-block → następna
            last_err = exc
    raise RuntimeError(f"żadna giełda nie odpowiada: {last_err}")


def run_report(
    bars: pl.DataFrame,
    strategy: str = "vote",
    strategy_params: "dict | None" = None,
    starting_cash: float = 10_000.0,
    out_json: "str | Path | None" = None,
    out_html: "str | Path | None" = None,
) -> dict:
    """Backtest/replay desku na podanych świecach + artefakty."""
    symbol = bars["symbol"][0] if "symbol" in bars.columns else "SYNTH"
    desk = Desk(
        DeskConfig(
            symbol=str(symbol),
            timeframe="1m",
            strategy=strategy,
            strategy_params=strategy_params or {},
            starting_cash=starting_cash,
            risk=RiskLimits(max_position_pct=0.5),
        )
    )
    summary = desk.run(bars)
    if out_json:
        Path(out_json).parent.mkdir(parents=True, exist_ok=True)
        Path(out_json).write_text(
            json.dumps(summary, indent=2, default=str), encoding="utf-8"
        )
    if out_html:
        generate_html_report(desk, out_html)
    return summary


def main(argv: "list[str] | None" = None) -> int:
    p = argparse.ArgumentParser(prog="desk-live")
    p.add_argument("--symbol", default="BTC/USDT")
    p.add_argument("--timeframe", default="1m")
    p.add_argument("--limit", type=int, default=1500)
    p.add_argument("--strategy", default="vote")
    p.add_argument("--exchanges", default=",".join(DEFAULT_EXCHANGES))
    p.add_argument("--out-dir", default="out/live")
    p.add_argument("--demo", action="store_true", help="dane syntetyczne (bez sieci)")
    args = p.parse_args(argv)

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    if args.demo:
        bars = generate_bars(n=args.limit, timeframe_ms=parse_timeframe(args.timeframe))
        source = "synthetic"
    else:
        bars, source = fetch_recent_bars(
            args.symbol, args.timeframe, args.limit, tuple(args.exchanges.split(","))
        )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    summary = run_report(
        bars,
        strategy=args.strategy,
        out_json=out / f"summary-{stamp}-{args.strategy}.json",
        out_html=out / f"report-{stamp}-{args.strategy}.html",
    )
    print(f"source={source}  symbol={summary['symbol']}  bars={summary['n_bars']}")
    print(
        f"equity={summary['final_equity']:.2f}  pnl={summary['total_pnl']:+.2f}  "
        f"dd={summary['max_drawdown']:.1%}  fills={summary['n_fills']}  "
        f"kill={summary['kill_switch']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
