"""Broker i źródła cen.

Trzy źródła, jeden interfejs:
- `PaperBroker` — księga papierowa (fill po cenie świecy + poślizg + fee);
- `CCXTMarketData` — ceny rynkowe z 100+ giełd (tylko odczyt, bez kluczy
  na dane publiczne); w CI (Actions) daje PRAWDZIWE dane, lokalnie wołamy
  kod z flagą `--source ccxt`;
- `ReplayMarket` — odtworzenie z nagranych ticków recorderem.

Nie ma tu żadnej funkcji „wyślij zlecenie na giełdę". Live execution to
osobny etap (ROADMAP 5) i wymaga kluczy + zgody. PaperBroker jest
jedynym miejscem, gdzie wolny „target_units" staje się transakcją.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import polars as pl

from .bars import ticks_to_bars


@dataclass
class Fill:
    ts_ms: int
    symbol: str
    side: str
    qty: float
    price: float
    fee: float
    slippage: float

    def to_dict(self) -> dict:
        return {
            "ts_ms": self.ts_ms,
            "symbol": self.symbol,
            "side": self.side,
            "qty": self.qty,
            "price": self.price,
            "fee": self.fee,
            "slippage": self.slippage,
        }


class PaperBroker:
    """Księga papierowa: cash + pozycje; fill zawsze NIEKORZYSTNY.

    `fee_rate` = ułamek notionalu; `slippage` = ułamek ceny dokładany
    niekorzystnie (kupno drożej, sprzedaż taniej). Domyślne wartości
    pesymistyczne: 0.1% fee + 0.02% slippage.
    """

    def __init__(
        self,
        starting_cash: float = 10_000.0,
        fee_rate: float = 0.001,
        slippage: float = 0.0002,
    ):
        self.starting_cash = starting_cash
        self.cash = starting_cash
        self.fee_rate = fee_rate
        self.slippage = slippage
        self.positions: dict[str, float] = {}
        self.fills: list[Fill] = []

    def position(self, symbol: str) -> float:
        return self.positions.get(symbol, 0.0)

    def market_order(
        self, symbol: str, target_qty: float, price: float, ts_ms: int
    ) -> "Fill | None":
        """Ustawia pozycję na `target_qty` (market, pełna realizacja)."""
        current = self.position(symbol)
        delta = target_qty - current
        if abs(delta) < 1e-12 or price <= 0:
            return None
        side = "buy" if delta > 0 else "sell"
        fill_price = price * (1.0 + self.slippage) if delta > 0 else price * (1.0 - self.slippage)
        notional = abs(delta) * fill_price
        fee = notional * self.fee_rate
        self.cash -= delta * fill_price + fee
        self.positions[symbol] = current + delta
        fill = Fill(
            ts_ms=ts_ms,
            symbol=symbol,
            side=side,
            qty=delta,
            price=fill_price,
            fee=fee,
            slippage=fill_price - price,
        )
        self.fills.append(fill)
        return fill

    def equity(self, prices: "dict[str, float]") -> float:
        return self.cash + sum(
            qty * prices.get(sym, 0.0) for sym, qty in self.positions.items()
        )

    def snapshot(self, prices: "dict[str, float]") -> dict:
        equity = self.equity(prices)
        return {
            "cash": self.cash,
            "equity": equity,
            "positions": dict(self.positions),
            "fills": [f.to_dict() for f in self.fills],
        }


class CCXTMarketData:
    """Tylko do odczytu, przez CCXT. Brak kluczy = tylko dane publiczne."""

    def __init__(self, exchange: str = "binance", api_key: "str | None" = None,
                 secret: "str | None" = None):
        try:
            import ccxt
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "ccxt nie jest zainstalowany; pip install ccxt"
            ) from exc
        cfg = {"options": {"defaultType": "spot"}}
        if api_key and secret:
            cfg.update({"apiKey": api_key, "secret": secret})
        self.ex = getattr(ccxt, exchange)(cfg)

    def fetch_ohlcv(self, symbol: str, timeframe: str = "1m", limit: int = 500):
        return self.ex.fetch_ohlcv(symbol, timeframe, limit=limit)

    def fetch_ticker(self, symbol: str) -> dict:
        t = self.ex.fetch_ticker(symbol)
        return {
            "symbol": symbol,
            "last": t.get("last"),
            "bid": t.get("bid"),
            "ask": t.get("ask"),
            "ts": t.get("timestamp"),
        }

    def fetch_order_book(self, symbol: str, limit: int = 20) -> dict:
        ob = self.ex.fetch_order_book(symbol, limit=limit)
        return {
            "symbol": symbol,
            "bids": ob.get("bids", [])[:limit],
            "asks": ob.get("asks", [])[:limit],
            "ts": ob.get("timestamp"),
        }

    @staticmethod
    def to_bars(ohlcv, symbol: str) -> pl.DataFrame:
        if not ohlcv:
            raise ValueError("pusta odpowiedź OHLCV")
        rows = [
            {
                "ts_ms": int(c[0]),
                "symbol": symbol,
                "open": float(c[1]),
                "high": float(c[2]),
                "low": float(c[3]),
                "close": float(c[4]),
                "volume": float(c[5]),
                "ticks": 0,
            }
            for c in ohlcv
        ]
        return pl.DataFrame(rows)


class ReplayMarket:
    """Świcidełko z nagranych ticków (lub syntetyki)."""

    def __init__(self, ticks: pl.DataFrame, timeframe: str = "1m", symbol: str | None = None):
        self.ticks = ticks
        self.timeframe = timeframe
        self.symbol = symbol

    def bars(self) -> pl.DataFrame:
        return ticks_to_bars(self.ticks, self.timeframe, self.symbol)
