"""Raport — „report card" jak QuantStats, ale self-contained HTML.

Zawsze zawiera metryki własne (portfolio.metrics) + wykresy (matplotlib,
base64 inline, zero zewnętrznych zasobów). Jeśli zainstalowany jest
`quantstats`, dołączamy też jego raport jako osobny plik.

Użycie:
    from quantlab_research.desk.report import generate_html_report
    generate_html_report(desk, "report.html")
"""

from __future__ import annotations

import base64
import io
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from . import portfolio


def _fig_b64(fig) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110, bbox_inches="tight")
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _charts(equity_curve: list[dict], decisions: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    eq = np.array([e["equity"] for e in equity_curve], dtype=float)
    ts = np.array([e["ts_ms"] for e in equity_curve], dtype=float)
    if len(eq) >= 2:
        fig, ax = plt.subplots(figsize=(9, 3.2))
        ax.plot(ts, eq, color="#4ea1ff", lw=1.4)
        ax.set_title("Equity (papierowe)")
        ax.grid(alpha=0.25)
        out["equity"] = _fig_b64(fig)

        dd = portfolio.drawdown_series(eq)
        fig, ax = plt.subplots(figsize=(9, 2.2))
        ax.fill_between(ts, dd, color="#ff5c5c", alpha=0.6)
        ax.set_title("Drawdown")
        ax.grid(alpha=0.25)
        out["drawdown"] = _fig_b64(fig)

        r = portfolio.returns_from_equity(eq)
        fig, ax = plt.subplots(figsize=(9, 2.2))
        ax.hist(r, bins=40, color="#9b7bff", alpha=0.8)
        ax.set_title("Rozkład zwrotów per świeca")
        ax.grid(alpha=0.25)
        out["returns"] = _fig_b64(fig)

    if decisions:
        rsi = np.array(
            [d["indicators"].get("rsi", np.nan) for d in decisions], dtype=float
        )
        if np.isfinite(rsi).any():
            fig, ax = plt.subplots(figsize=(9, 2.0))
            ax.plot(rsi, color="#37d67a", lw=0.9)
            ax.axhline(70, color="#ff5c5c", ls="--", lw=0.8)
            ax.axhline(30, color="#4ea1ff", ls="--", lw=0.8)
            ax.set_title("RSI w czasie")
            ax.grid(alpha=0.25)
            out["rsi"] = _fig_b64(fig)
    return out


def _table(headers: list[str], rows: list[list[object]]) -> str:
    if not rows:
        return "<p><i>brak</i></p>"
    th = "".join(f"<th>{h}</th>" for h in headers)
    tr = "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows
    )
    return f"<table class='tbl'><tr>{th}</tr>{tr}</table>"


def generate_html_report(desk, path: "str | Path") -> Path:
    snap = desk.snapshot(tail=10_000)
    m = snap["metrics"]
    charts = _charts(snap["equity_curve"], snap["decisions"])

    cards = "".join(
        f"<div class='card'><div class='k'>{k}</div><div class='v'>{v}</div></div>"
        for k, v in [
            ("Equity", f"{m['final_equity']:,.2f}"),
            ("Total PnL", f"{m['total_pnl']:+,.2f}"),
            ("Sharpe", f"{m['sharpe']:.2f}"),
            ("Sortino", f"{m['sortino']:.2f}"),
            ("Max DD", f"{m['max_drawdown']:.1%}"),
            ("Win rate", f"{m['win_rate']:.1%}"),
            ("Expectancy", f"{m['expectancy']:+.5f}"),
            ("Fills", f"{m['n_fills']}"),
            ("Fees", f"{m['total_fees']:,.2f}"),
            ("Kill switch", "ON" if m["kill_switch"] else "off"),
        ]
    )
    imgs = "".join(f"<img src='data:image/png;base64,{v}'/>" for v in charts.values())

    dec_rows = [
        [
            d["ts_ms"],
            f"{d['price']:.5f}",
            d["signal_reason"][:70],
            "TAK" if d["allowed"] else "NIE",
            d["risk_reason"][:50],
            f"{d['position']:+.3f}",
        ]
        for d in snap["decisions"][-30:]
    ]
    fill_rows = [
        [f["ts_ms"], f["side"], f"{f['qty']:+.3f}", f"{f['price']:.5f}", f"{f['fee']:.4f}"]
        for f in snap["fills"][-30:]
    ]

    html = f"""<!doctype html><html lang="pl"><head><meta charset="utf-8">
<title>quantlab desk — raport</title>
<style>
 body{{background:#0e1116;color:#e6edf3;font:14px/1.45 -apple-system,Segoe UI,Roboto,sans-serif;margin:24px}}
 h1{{font-size:20px}} h2{{font-size:15px;margin-top:24px;color:#8b949e}}
 .cards{{display:flex;flex-wrap:wrap;gap:10px;margin:14px 0}}
 .card{{background:#161b22;border:1px solid #21262d;border-radius:8px;padding:10px 14px;min-width:110px}}
 .k{{color:#8b949e;font-size:11px;text-transform:uppercase;letter-spacing:.05em}}
 .v{{font-size:19px;font-weight:600;margin-top:4px}}
 img{{max-width:100%;background:#161b22;border:1px solid #21262d;border-radius:8px;margin:6px 0}}
 .tbl{{border-collapse:collapse;font-size:12px;margin-top:6px}}
 .tbl th,.tbl td{{border:1px solid #21262d;padding:4px 8px;text-align:left}}
 .tbl th{{background:#161b22;color:#8b949e}}
</style></head><body>
<h1>quantlab desk — raport</h1>
<p><b>{m['symbol']}</b> · timeframe {m['timeframe']} · strategia {m['strategy']} ·
{{NBARS}} świec · equity start {m['starting_cash']:,.2f}</p>
<div class="cards">{cards}</div>
<h2>Wykresy</h2>{imgs}
<h2>Ostatnie decyzje</h2>{_table(["ts_ms","cena","sygnał","allowed","risk","pozycja"], dec_rows)}
<h2>Ostatnie wypełnienia</h2>{_table(["ts_ms","side","qty","cena","fee"], fill_rows)}
<p style="color:#8b949e;font-size:12px">Wygenerowano przez quantlab_research.desk.report.
Papierowy backtest — nie jest to porada inwestycyjna.</p>
</body></html>"""
    html = html.replace("{NBARS}", str(m["n_bars"]))
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(html, encoding="utf-8")
    return p


def generate_markdown(desk) -> str:
    m = desk.summary()
    lines = [
        f"# quantlab desk — {m['symbol']} ({m['timeframe']}, {m['strategy']})",
        "",
        f"- equity: **{m['final_equity']:,.2f}** (start {m['starting_cash']:,.2f})",
        f"- PnL: **{m['total_pnl']:+,.2f}**, fees {m['total_fees']:,.2f}",
        f"- Sharpe: {m['sharpe']:.2f}, Sortino: {m['sortino']:.2f}, maxDD {m['max_drawdown']:.1%}",
        f"- win rate {m['win_rate']:.1%}, expectancy {m['expectancy']:+.5f}",
        f"- fills {m['n_fills']}, kill switch {'ON' if m['kill_switch'] else 'off'}",
        "",
        "_Papierowy backtest. Nie jest to porada inwestycyjna._",
    ]
    return "\n".join(lines)


def try_quantstats(desk, path: "str | Path") -> "Path | None":
    """Opcjonalnie: raport QuantStats (jeśli zainstalowany)."""
    try:
        import quantstats  # type: ignore
    except Exception:
        return None
    eq = desk.equity_curve
    if len(eq) < 10:
        return None
    import pandas as pd  # quantstats wymaga pandas

    s = pd.Series(
        [e["equity"] for e in eq],
        index=pd.to_datetime([e["ts_ms"] for e in eq], unit="ms"),
    )
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    quantstats.reports.html(s, output=str(p), title="quantlab desk")
    return p
