"""Ingest tekstów komunikatów FOMC + walidacja text→feature (Etap 3, #16).

Pobiera oficjalne komunikaty prasowe decyzji FOMC (federalreserve.gov,
domena publiczna) dla dat z research/data/events/fomc_dates.csv, zapisuje
jako zwykły tekst w research/data/events/fomc_texts/ (commitowane — jak
snapshoty FRED: powtarzalność offline), a potem waliduje cechy tekstowe
z textfeatures.py przeciw zwrotom złota wokół zdarzenia.

Protokół uczciwości:
- KeywordExtractor to KONTROLA BAZOWA — LLM musi go pobić na tej samej
  metryce, żeby uzasadnić koszt (DECISIONS.md → „LLM w warstwie 3").
- Kontrola negatywna: permutacja stance między zdarzeniami; raportujemy
  percentyl prawdziwej korelacji w rozkładzie null (1000 permutacji).
- Stabilność w czasie zamiast punktowego p-value: metryki osobno dla
  pierwszej i drugiej połowy okresu (chronologicznie).
- Kierunek hipotezy zarejestrowany ex ante: jastrzębi komunikat (+stance)
  → złoto w dół, więc oczekiwana korelacja stance↔zwrot jest UJEMNA.
"""

from __future__ import annotations

import html as html_mod
import json
import re
import sys
import time
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

import numpy as np
import polars as pl

from quantlab_research.events import EVENTS_DIR, load_event_dates
from quantlab_research.textfeatures import EventFeatures, KeywordExtractor

TEXTS_DIR = EVENTS_DIR / "fomc_texts"
# Strona Fed odpowiada 403 na nieprzeglądarkowe User-Agenty (sprawdzone
# 2026-07-16) — przedstawiamy się standardowo; tempo i tak dławi delay_s.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        " (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}


def statement_url(date_iso: str) -> str:
    """URL komunikatu decyzji FOMC (wzorzec 'monetary<YYYYMMDD>a.htm'
    stabilny dla całego zakresu 2022–2025)."""
    return (
        "https://www.federalreserve.gov/newsevents/pressreleases/"
        f"monetary{date_iso.replace('-', '')}a.htm"
    )


_TAG_RE = re.compile(r"<script.*?</script>|<style.*?</style>|<[^>]+>", re.DOTALL)


class _ArticleExtractor(HTMLParser):
    """Zbiera tekst z wnętrza <div id="article"> (śledzi zagnieżdżenie
    divów — regex nie umie znaleźć domykającego znacznika)."""

    def __init__(self) -> None:
        super().__init__()
        self.depth = 0  # 0 = poza artykułem
        self.chunks: list[str] = []
        self._skip = 0  # wewnątrz <script>/<style>

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        if tag == "div":
            if self.depth > 0:
                self.depth += 1
            elif dict(attrs).get("id") == "article":
                self.depth = 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        if tag == "div" and self.depth > 0:
            self.depth -= 1

    def handle_data(self, data: str) -> None:
        if self.depth > 0 and not self._skip:
            self.chunks.append(data)


def html_to_text(page: str) -> str:
    """Zdziera HTML do tekstu. Preferuje <div id="article"> (treść komunikatu
    na stronach Fed); w razie zmiany szablonu bierze całą stronę — słownik
    i LLM są odporne na nawigacyjny szum bardziej niż na brak treści."""
    parser = _ArticleExtractor()
    parser.feed(page)
    if parser.chunks:
        text = " ".join(parser.chunks)
    else:
        text = html_mod.unescape(_TAG_RE.sub(" ", page))
    return re.sub(r"\s+", " ", text).replace("﻿", "").strip()


def fetch_statements(
    dates_iso: list[str],
    out_dir: Path = TEXTS_DIR,
    delay_s: float = 0.5,
    force: bool = False,
) -> dict[str, Path]:
    """Pobiera brakujące komunikaty do <out_dir>/<data>.txt (istniejących
    nie dotyka — ingest jest idempotentny). Zwraca {data: ścieżka}."""
    out_dir.mkdir(parents=True, exist_ok=True)
    saved: dict[str, Path] = {}
    for date_iso in dates_iso:
        path = out_dir / f"{date_iso}.txt"
        if path.exists() and not force:
            saved[date_iso] = path
            continue
        req = urllib.request.Request(statement_url(date_iso), headers=HEADERS)
        with urllib.request.urlopen(req, timeout=30) as resp:
            page = resp.read().decode("utf-8", errors="replace")
        text = html_to_text(page)
        if len(text) < 500:
            raise ValueError(f"podejrzanie krótki komunikat {date_iso} ({len(text)} znaków)")
        path.write_text(text, encoding="utf-8")
        saved[date_iso] = path
        time.sleep(delay_s)
    return saved


def load_texts(texts_dir: Path = TEXTS_DIR) -> dict[str, str]:
    """{data ISO: tekst} z zapisanych plików, chronologicznie."""
    return {
        p.stem: p.read_text(encoding="utf-8")
        for p in sorted(texts_dir.glob("*.txt"))
    }


# ------------------------- walidacja stance → zwrot -------------------------


def daily_closes(h1: pl.DataFrame) -> pl.DataFrame:
    """H1 (ts_ms, close) → dzienne zamknięcia (date, close)."""
    return (
        h1.with_columns(date=pl.from_epoch("ts_ms", time_unit="ms").dt.date())
        .group_by("date")
        .agg(close=pl.col("close").last())
        .sort("date")
    )


def event_forward_returns(
    closes: pl.DataFrame, dates_iso: list[str], horizon_days: int
) -> dict[str, float]:
    """Log-zwrot (%) od zamknięcia sesji PRZED zdarzeniem do zamknięcia
    `horizon_days` sesji po bazie (horizon=1 = sesja zdarzenia: publikacja
    14:00 ET wypada przed dziennym zamknięciem)."""
    date_list = closes["date"].to_list()
    close_arr = closes["close"].to_numpy()
    out: dict[str, float] = {}
    for date_iso in dates_iso:
        event_day = pl.Series([date_iso]).str.to_date()[0]
        base = int(np.searchsorted(np.array(date_list), event_day)) - 1
        pos = base + horizon_days
        if base < 0 or pos >= len(close_arr):
            continue
        out[date_iso] = float(np.log(close_arr[pos] / close_arr[base]) * 100.0)
    return out


def stance_validation(
    features: dict[str, EventFeatures],
    returns: dict[str, float],
    n_perm: int = 1000,
    seed: int = 7,
) -> dict:
    """Korelacja stance↔zwrot + kontrola permutacyjna i stabilność połówek.

    Hipoteza ex ante: korelacja UJEMNA (jastrzębi → złoto w dół).
    perm_pctl = percentyl prawdziwej korelacji w rozkładzie null;
    dla hipotezy ujemnej „dobrze" znaczy nisko (≤ 5)."""
    keys = sorted(set(features) & set(returns))
    stance = np.array([features[k].stance for k in keys])
    rets = np.array([returns[k] for k in keys])
    n = len(keys)
    if n < 8 or np.std(stance) == 0 or np.std(rets) == 0:
        return {"n": n, "corr": float("nan"), "uwaga": "za mało zdarzeń/wariancji"}
    corr = float(np.corrcoef(stance, rets)[0, 1])

    rng = np.random.default_rng(seed)
    null = np.array(
        [np.corrcoef(rng.permutation(stance), rets)[0, 1] for _ in range(n_perm)]
    )
    pctl = float((null < corr).mean() * 100.0)

    half = n // 2
    def _corr(sl: slice) -> float:
        s, r = stance[sl], rets[sl]
        if np.std(s) == 0 or np.std(r) == 0:
            return float("nan")
        return float(np.corrcoef(s, r)[0, 1])

    active = stance != 0
    hit = float((np.sign(-stance[active]) == np.sign(rets[active])).mean()) if active.any() else float("nan")
    return {
        "n": n,
        "corr": corr,
        "perm_pctl": pctl,
        "corr_1_polowa": _corr(slice(0, half)),
        "corr_2_polowa": _corr(slice(half, n)),
        "sign_hit_rate": hit,
        "n_aktywnych_stance": int(active.sum()),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI: pobiera brakujące teksty i waliduje KeywordExtractor (kontrolę
    bazową) na złocie. `--no-fetch` = tylko walidacja z plików lokalnych."""
    args = argv if argv is not None else sys.argv[1:]
    dates = [d.date().isoformat() for d in load_event_dates(EVENTS_DIR / "fomc_dates.csv")]

    if "--no-fetch" not in args:
        print(f"pobieram brakujące komunikaty ({len(dates)} dat)…")
        fetch_statements(dates)
    texts = load_texts()
    print(f"tekstów: {len(texts)} (zakres {min(texts)} → {max(texts)})")

    extractor = KeywordExtractor()
    feats = {k: f for k, f in ((k, extractor.extract(t)) for k, t in texts.items()) if f}

    from quantlab_research.history import load_gold_history

    closes = daily_closes(load_gold_history()["oos"])
    report: dict[str, dict] = {}
    for horizon in (1, 2, 4):
        rets = event_forward_returns(closes, list(feats), horizon)
        report[f"h{horizon}d"] = stance_validation(feats, rets)

    print("\n=== KeywordExtractor (kontrola bazowa) vs zwroty złota ===")
    print("hipoteza ex ante: corr UJEMNA (jastrzębi → złoto w dół)")
    for k, v in report.items():
        print(f"  {k}: {v}")
    print("\n--- linia do research/experiments.jsonl ---")
    print(json.dumps({"kind": "fomc_text_keyword_baseline", "results": report}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
