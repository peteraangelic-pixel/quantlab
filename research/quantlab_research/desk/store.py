"""Zapis stanu: JSONL (decyzje, wypełnienia), Parquet (świece) i TimescaleDB.

Filozofia DECISIONS.md: zapisujemy surowe fakty. JSONL jest append-only
(można go przeczytać po awarii), Parquet daje szybkie odczyty, a
TimescaleDB jest OPCJONALNYM backendem dla długich serii (docker-compose
w repo). Desk działa bez bazy — baza to tylko dodatkowa składka.
"""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl


class JsonlStore:
    """Append-only log decyzji/wypełnień. Niezmienny po zapisaniu."""

    def __init__(self, path: "str | Path"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: dict) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def read_all(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out


class ParquetStore:
    """Snapshoty świec i logów — łatwe do współdzielenia z CI/artifactami."""

    def __init__(self, path: "str | Path"):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)

    def write_bars(self, df: pl.DataFrame, name: str = "bars.parquet") -> Path:
        p = self.path / name
        df.write_parquet(p, compression="snappy")
        return p

    def write_records(self, records: list[dict], name: str) -> Path:
        p = self.path / name
        if records:
            pl.DataFrame(records).write_parquet(p, compression="snappy")
        return p


TIMESCALE_SCHEMA = """
CREATE TABLE IF NOT EXISTS bars (
    ts_ms    BIGINT NOT NULL,
    symbol   TEXT   NOT NULL,
    open     DOUBLE PRECISION,
    high     DOUBLE PRECISION,
    low      DOUBLE PRECISION,
    close    DOUBLE PRECISION,
    volume   DOUBLE PRECISION,
    ticks    INTEGER,
    PRIMARY KEY (ts_ms, symbol)
);
SELECT create_hypertable('bars', 'ts_ms', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS fills (
    ts_ms    BIGINT NOT NULL,
    symbol   TEXT   NOT NULL,
    side     TEXT,
    qty      DOUBLE PRECISION,
    price    DOUBLE PRECISION,
    fee      DOUBLE PRECISION,
    slippage DOUBLE PRECISION,
    PRIMARY KEY (ts_ms, symbol, side, price)
);
SELECT create_hypertable('fills', 'ts_ms', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS decisions (
    ts_ms    BIGINT NOT NULL,
    symbol   TEXT   NOT NULL,
    payload  JSONB,
    PRIMARY KEY (ts_ms, symbol)
);
"""


class TimescaleStore:
    """Opcjonalny backend. `url` np. postgresql://user:pass@host:5432/quantlab."""

    def __init__(self, url: "str | None" = None):
        self.url = url or _env_url()
        self._conn = None

    def connect(self):
        try:
            import psycopg  # type: ignore
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("psycopg nie jest zainstalowany") from exc
        self._conn = psycopg.connect(self.url)
        return self._conn

    def init_schema(self) -> None:
        if self._conn is None:
            self.connect()
        with self._conn.cursor() as cur:
            cur.execute(TIMESCALE_SCHEMA)
        self._conn.commit()

    def insert_bars(self, df: pl.DataFrame) -> int:
        if self._conn is None:
            self.connect()
        rows = df.select(
            "ts_ms", "symbol", "open", "high", "low", "close", "volume", "ticks"
        ).iter_rows()
        with self._conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO bars (ts_ms, symbol, open, high, low, close, volume, ticks)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT DO NOTHING""",
                rows,
            )
        self._conn.commit()
        return len(df)


def _env_url() -> "str | None":
    import os

    return os.environ.get("TIMESCALE_URL")
