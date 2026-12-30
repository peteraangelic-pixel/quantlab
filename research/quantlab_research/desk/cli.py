"""CLI desku.

    python -m quantlab_research.desk.cli doctor
    python -m quantlab_research.desk.cli backtest --strategy rsi --report report.html
    python -m quantlab_research.desk.cli run --port 8000
    python -m quantlab_research.desk.cli mcp

`backtest` domyślnie bierze dane syntetyczne (deterministyczne). Źródła:
  --source synthetic   (default; demo/CI)
  --source ticks       (nagrane ticki recorderem: --data ../data/ticks)
  --source ccxt        (giełda publiczna, np. --symbol BTC/USDT)
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
from pathlib import Path


def _cmd_doctor(args) -> int:
    import numpy
    import polars

    print(f"python   {platform.python_version()} ({sys.executable})")
    print(f"polars   {polars.__version__}")
    print(f"numpy    {numpy.__version__}")
    for name in ("matplotlib", "fastapi", "uvicorn", "ccxt", "fastmcp", "talib",
                 "quantstats", "skfolio", "psycopg"):
        try:
            mod = __import__(name)
            print(f"{name:9} {getattr(mod, '__version__', 'zainstalowany')}")
        except Exception:
            print(f"{name:9} —")
    data = Path(args.data)
    print(f"data     {data} {'OK' if data.exists() else '(brak — użyj --source synthetic)'}")
    return 0


def _load_bars(args) -> "object":
    if args.source == "synthetic":
        from .synthetic import generate_bars

        return generate_bars(n=args.n, timeframe_ms=_tf(args.timeframe), seed=args.seed)
    if args.source == "ticks":
        from quantlab_research.ticks import load_ticks

        from .bars import ticks_to_bars

        df = load_ticks(args.data)
        return ticks_to_bars(df, args.timeframe, args.symbol)
    if args.source == "ccxt":
        from .broker import CCXTMarketData

        m = CCXTMarketData(args.exchange)
        ohlcv = m.fetch_ohlcv(args.symbol, args.timeframe, limit=args.n)
        return CCXTMarketData.to_bars(ohlcv, args.symbol)
    raise SystemExit(f"nieznane źródło {args.source!r}")


def _tf(tf: str) -> int:
    from .bars import parse_timeframe

    return parse_timeframe(tf)


def _make_desk(args, symbol: str):
    from .desk import Desk, DeskConfig
    from .risk import RiskLimits

    params = json.loads(args.params) if args.params else {}
    cfg = DeskConfig(
        symbol=symbol,
        timeframe=args.timeframe,
        starting_cash=args.cash,
        fee_rate=args.fee,
        slippage=args.slippage,
        strategy=args.strategy,
        strategy_params=params,
        risk=RiskLimits(
            max_position_pct=args.max_position_pct,
            max_daily_loss_pct=args.max_daily_loss,
            max_drawdown_pct=args.max_drawdown,
            max_orders_per_hour=args.max_orders_per_hour,
        ),
    )
    return Desk(cfg)


def _cmd_backtest(args) -> int:
    from .report import generate_html_report, generate_markdown

    bars = _load_bars(args)
    symbol = args.symbol if args.symbol else (
        bars["symbol"][0] if hasattr(bars, "columns") and "symbol" in bars.columns else "SYNTH"
    )
    desk = _make_desk(args, symbol)
    summary = desk.run(bars)
    print(generate_markdown(desk))
    if args.json:
        Path(args.json).write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
        print(f"\nJSON: {args.json}")
    if args.report:
        p = generate_html_report(desk, args.report)
        print(f"raport: {p}")
    return 0


def _cmd_report(args) -> int:
    args.report = args.out
    rc = _cmd_backtest(args)
    if rc == 0:
        print(f"raport zapisany: {args.out}")
    return rc


def _cmd_run(args) -> int:
    from .dashboard import run_demo

    print(f"desk na żywo: http://0.0.0.0:{args.port}  (Ctrl+C)")
    run_demo(
        port=args.port,
        n_bars=args.n,
        interval=args.interval,
        strategy=args.strategy,
        timeframe=args.timeframe,
    )
    return 0


def _cmd_mcp(args) -> int:
    from .mcp_server import create_mcp

    mcp = create_mcp()
    mcp.run()
    return 0


def _cmd_fivemin(args) -> int:
    from .fivemin import FiveMinConfig, simulate
    from .synthetic import generate_bars

    bars = generate_bars(n=args.n, timeframe_ms=_tf(args.timeframe),
                         seed=args.seed)
    cfg = FiveMinConfig(fee_rate=args.fee, min_price=args.min_price,
                        max_price=args.max_price, edge_min=args.edge)
    s = simulate(bars, cfg, out=args.out)
    print(json.dumps(s, indent=2, ensure_ascii=False))
    print(f"\nPAPER ONLY — okna: {s['windows_seen']}, wejścia: {s['entered']}, "
          f"skip-rate: {s['skip_rate']:.0%}, PnL: {s['pnl_usd']:+.2f} USD "
          f"(opłaty {s['fees_usd']:.2f}). Wyniki → {args.out}")
    return 0


def _cmd_hflab(args) -> int:
    """HF Microstructure Lab: ticki → OFI → walk-forward → rejestr → retrain."""
    from .learning import ExperimentStore, retrain, walk_forward
    from .maker import MakerBroker  # noqa: F401 (referencja modułu)
    from .microstructure import compute_micro_features, micro_edge_summary, ofi_mean_reversion

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    from .bars import ticks_to_bars
    from .synthetic import generate_ticks

    ticks = generate_ticks(n=args.ticks, seed=args.seed)
    feats = compute_micro_features(ticks, args.timeframe)
    print("mikrostruktura:", json.dumps(micro_edge_summary(feats), indent=2))

    bars = ticks_to_bars(ticks, args.timeframe)
    factory = lambda params: ofi_mean_reversion(  # noqa: E731
        feats, enter=params["enter"], weight=args.weight
    )
    grid = [{"enter": float(e)} for e in args.enters.split(",")]
    registry = ExperimentStore(out / "experiments.jsonl")
    summary = walk_forward(
        bars,
        factory,
        grid,
        timeframe=args.timeframe,
        k_folds=args.folds,
        fee_rate=0.0002,  # MAKER — cały sens HF; taker 0.1% zjada edge
        registry=registry,
        tags={"source": "synthetic", "strategy": "ofi_mean_reversion"},
    )
    print(
        f"\nwalk-forward: folds={summary['k_folds']} trials={summary['n_trials']} "
        f"| OOS PnL={summary['oos_total_pnl']:+.2f} "
        f"| DSR={summary['dsr']['dsr'] and round(summary['dsr']['dsr'], 3)} "
        f"| accepted={summary['accepted']}"
    )
    best = retrain(registry.path, out / "best_config.json")
    print("retrain → best_config.json:", json.dumps(best, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="quantlab-desk",
        description="Papierowy desk badawczy quantlab (backtest/replay/dashboard/MCP).",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor", help="środowisko i zależności")
    d.add_argument("--data", default="../data/ticks")
    d.set_defaults(func=_cmd_doctor)

    def add_common(sp, source_default="synthetic"):
        sp.add_argument("--source", default=source_default,
                        choices=["synthetic", "ticks", "ccxt"])
        sp.add_argument("--data", default="../data/ticks", help="katalog z tickami (source=ticks)")
        sp.add_argument("--symbol", default=None)
        sp.add_argument("--timeframe", default="1m")
        sp.add_argument("--strategy", default="rsi")
        sp.add_argument("--params", default=None, help="JSON z parametrami strategii")
        sp.add_argument("--n", type=int, default=1500)
        sp.add_argument("--seed", type=int, default=7)
        sp.add_argument("--exchange", default="binance")
        sp.add_argument("--cash", type=float, default=10_000.0)
        sp.add_argument("--fee", type=float, default=0.001)
        sp.add_argument("--slippage", type=float, default=0.0002)
        sp.add_argument("--max-position-pct", type=float, default=0.5,
                        help="maks. ułamek equity na pozycję (domyślnie 0.5)")
        sp.add_argument("--max-daily-loss", type=float, default=0.05)
        sp.add_argument("--max-drawdown", type=float, default=0.15)
        sp.add_argument("--max-orders-per-hour", type=int, default=120)

    b = sub.add_parser("backtest", help="backtest na syntetykach/tickach/giełdzie")
    add_common(b)
    b.add_argument("--json", default=None, help="zapisz metryki do JSON")
    b.add_argument("--report", default=None, help="zapisz raport HTML")
    b.set_defaults(func=_cmd_backtest)

    r = sub.add_parser("report", help="backtest + raport HTML")
    add_common(r)
    r.add_argument("--out", default="report.html")
    r.set_defaults(func=_cmd_report)

    run = sub.add_parser("run", help="dashboard na żywo (dane syntetyczne)")
    run.add_argument("--port", type=int, default=8000)
    run.add_argument("--n", type=int, default=2000)
    run.add_argument("--interval", type=float, default=0.05)
    run.add_argument("--strategy", default="rsi")
    run.add_argument("--timeframe", default="1m")
    run.set_defaults(func=_cmd_run)

    mcp = sub.add_parser("mcp", help="serwer MCP (FastMCP) dla AI")
    mcp.set_defaults(func=_cmd_mcp)

    h = sub.add_parser("hflab", help="HF Microstructure Lab: OFI + walk-forward + retrain")
    h.add_argument("--ticks", type=int, default=40_000)
    h.add_argument("--timeframe", default="1m")
    h.add_argument("--seed", type=int, default=11)
    h.add_argument("--folds", type=int, default=4)
    h.add_argument("--enters", default="0.3,0.4,0.5,0.6,0.7",
                   help="próg OFI do grid search (po przecinku)")
    h.add_argument("--weight", type=float, default=0.5)
    h.add_argument("--out-dir", default="out/hflab")
    h.set_defaults(func=_cmd_hflab)

    fm = sub.add_parser("fivemin",
                        help="symulator 5-min UP/DOWN BTC — WYŁĄCZNIE paper "
                             "(Polymarket jako arena wykonawcza wykluczony w PL)")
    fm.add_argument("--n", type=int, default=3000, help="liczba świec syntetycznych")
    fm.add_argument("--timeframe", default="1m",
                    help="rozdzielczość świec (5s/10s daje gęstszy TWAP)")
    fm.add_argument("--seed", type=int, default=11)
    fm.add_argument("--fee", type=float, default=0.02)
    fm.add_argument("--min-price", type=float, default=0.05)
    fm.add_argument("--max-price", type=float, default=0.70)
    fm.add_argument("--edge", type=float, default=0.02)
    fm.add_argument("--out", default="out/fivemin/fivemin.json")
    fm.set_defaults(func=_cmd_fivemin)
    return p


def main(argv: "list[str] | None" = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
