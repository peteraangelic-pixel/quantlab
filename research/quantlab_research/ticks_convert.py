"""Konwersja eksportow CSV TickExportera do cache'u parquet.

Wejscie: pliki `<SYMBOL>_ticks_YYYY-MM.csv` (naglowek: timestamp_ms,bid,ask)
z cBota TickExporter (eksport na "Tick data from server").
Wyjscie: `<SYMBOL>_ticks_YYYY-MM.parquet` — format uzywany przez
cbot_replay, smc_tick_control, breakout_lab.

Cache parquet jest DANYMI POCHODNYMI (nie commitowac; 1.6+ GB) — ten skrypt
jest po to, zeby dalo sie go odtworzyc jedna komenda po utracie scratchpadu.

CLI:
    python -m quantlab_research.ticks_convert <kat_csv> <kat_parquet>

Skanuje <kat_csv> rekurencyjnie; pomija pliki, ktore juz maja parquet.
"""

from __future__ import annotations

import glob
import os
import re
import sys

import pandas as pd

PATTERN = re.compile(r"([A-Z0-9]+)_ticks_(\d{4}-\d{2})\.csv$")


def main():
    src, dst = sys.argv[1], sys.argv[2]
    os.makedirs(dst, exist_ok=True)
    n_done = n_skip = 0
    for f in sorted(glob.glob(os.path.join(src, "**", "*_ticks_*.csv"), recursive=True)):
        m = PATTERN.search(os.path.basename(f))
        if not m:
            continue
        sym, mo = m.group(1), m.group(2)
        out = os.path.join(dst, f"{sym}_ticks_{mo}.parquet")
        if os.path.exists(out):
            n_skip += 1
            continue
        d = pd.read_csv(f)
        assert list(d.columns) == ["timestamp_ms", "bid", "ask"], \
            f"nieoczekiwane kolumny w {f}: {list(d.columns)}"
        d.to_parquet(out, index=False)
        n_done += 1
        print(f"  {sym} {mo}: {len(d):,} tikow", flush=True)
    print(f"skonwertowano {n_done}, pominieto (istnialy) {n_skip}")


if __name__ == "__main__":
    main()
