"""Maker-only broker + klient Binance Spot Testnet.

Dlaczego maker: patrz liczbę z docs/DESK.md — taker 0.10%/stronę zjada
200 mikro-transakcji dziennie (drag 10%/dzień), maker 0.02% zjada 2%.
HF jest wykonalny TYLKO z zleceniami pasywnymi — kosztem „adverse
selection": nasze zlecenie wypełnia się częściej wtedy, gdy rynek idzie
PRZECIWKO nam (to jest cena tania egzekucji; artykuł z posta mówi to wprost).

MakerBroker modeluje to uczciwie na świecach:
- zlecenie QUEUED na zamknięciu świecy (limit ± offset od ceny),
- wypełnienie dopiero na NASTĘPNEJ świecy, gdy high/low PRZEKRACZA limit,
- fee maker (domyślnie 2 bp; 0 = „market maker z rebate'em" do testów),
- niewypełnione zlecenie wygasa po ttl świecach.
To model MINUSOWY w sensie kolejki: nie symulujemy pozycji w kolejce
księgi — realne wypełnienie może być trudniejsze. Testnet i tak jest
ostatecznym sędzią.

TestnetClient = prawdziwe zlecenia DEMO na Binance Spot Testnet
(testnet.binance.vision, klucze z env BINANCE_TESTNET_KEY/_SECRET).
Bez kluczy podnosi jasny błąd — wtedy używamy MakerBroker (paper).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from .broker import Fill


@dataclass
class PendingOrder:
    ts_ms: int
    symbol: str
    delta: float  # +buy / -sell (docelowa ZMIANA pozycji)
    limit_price: float
    bars_seen: int = 0  # ile zamkniętych świec zlecenie czeka (TTL)


class MakerBroker:
    """Księga maker-only: zlecenia limit, fill tylko przy przebiciu ceny.

    Interfejs zgodny z PaperBroker (position/equity/snapshot/market_order),
    więc Desk używa go zamiennie. Różnica: `market_order` NIE wypełnia
    od razu — kolejkuję limit; fill następuje w `on_bar_close` kolejnej
    świecy, jeśli high/low ją przebije. `flatten` (kill switch) wypełnia
    NATYCHMIAST jak taker — redukcja ryzyka nie może czekać na fill.
    """

    def __init__(
        self,
        starting_cash: float = 10_000.0,
        maker_fee_rate: float = 0.0002,
        taker_fee_rate: float = 0.001,
        offset: float = 0.0001,
        ttl_bars: int = 1,
    ):
        self.starting_cash = starting_cash
        self.cash = starting_cash
        self.maker_fee_rate = maker_fee_rate
        self.taker_fee_rate = taker_fee_rate
        self.offset = offset
        self.ttl_bars = ttl_bars
        self.positions: dict[str, float] = {}
        self.fills: list[Fill] = []
        self.pending: list[PendingOrder] = []
        self.cancelled = 0

    # -- zgodność z PaperBroker -----------------------------------------
    def position(self, symbol: str) -> float:
        return self.positions.get(symbol, 0.0)

    def equity(self, prices: "dict[str, float]") -> float:
        return self.cash + sum(
            qty * prices.get(sym, 0.0) for sym, qty in self.positions.items()
        )

    def snapshot(self, prices: "dict[str, float]") -> dict:
        return {
            "cash": self.cash,
            "equity": self.equity(prices),
            "positions": dict(self.positions),
            "fills": [f.to_dict() for f in self.fills],
            "pending": len(self.pending),
        }

    def market_order(
        self, symbol: str, target_qty: float, price: float, ts_ms: int
    ) -> "Fill | None":
        """TARGET → zlecenie maker (limit). Fill w następnej świecy."""
        current = self.position(symbol)
        delta = target_qty - current
        if abs(delta) < 1e-12 or price <= 0:
            return None
        limit = price * (1 - self.offset) if delta > 0 else price * (1 + self.offset)
        self.pending.append(PendingOrder(ts_ms, symbol, delta, limit))
        return None

    def flatten(self, symbol: str, price: float, ts_ms: int) -> "Fill | None":
        """Kill switch: natychmiastowe spłaszczenie jak TAKER (bez czekania).

        księgowanie jak w PaperBroker.market_order: cash -= delta × price.
        (bug fix: wcześniej `current` zamiast `delta` — przy spłaszczaniu
        shorta cash rosło zamiast maleć; test test_maker_flatten łapie).
        """
        current = self.position(symbol)
        if abs(current) < 1e-12:
            return None
        delta = -current  # do zera
        fill_price = price * (1 - 0.0002) if delta < 0 else price * (1 + 0.0002)
        notional = abs(delta) * fill_price
        fee = notional * self.taker_fee_rate
        self.cash -= delta * fill_price + fee
        self.positions[symbol] = 0.0
        self.pending = [p for p in self.pending if p.symbol != symbol]
        fill = Fill(ts_ms, symbol, "sell" if delta < 0 else "buy", delta,
                    fill_price, fee, fill_price - price)
        self.fills.append(fill)
        return fill

    # -- pętla świec ------------------------------------------------------
    def on_bar_close(self, bar: dict) -> "list[Fill]":
        """Przetwórz oczekujące zlecenia na ZAMKNIĘTEJ świecy (desk hook)."""
        hi, lo, ts = float(bar["high"]), float(bar["low"]), int(bar["ts_ms"])
        symbol = bar.get("symbol", "")
        made: list[Fill] = []
        still: list[PendingOrder] = []
        for p in self.pending:
            if p.symbol != symbol:
                still.append(p)
                continue
            hit = p.delta > 0 and lo <= p.limit_price
            hit = hit or (p.delta < 0 and hi >= p.limit_price)
            if hit:
                filled_qty = p.delta  # pełna realizacja (model bez kolejki)
                price = p.limit_price
                fee = abs(filled_qty) * price * self.maker_fee_rate
                self.cash -= filled_qty * price + fee
                self.positions[p.symbol] = self.position(p.symbol) + filled_qty
                fill = Fill(ts, p.symbol, "buy" if filled_qty > 0 else "sell",
                            filled_qty, price, fee, 0.0)
                self.fills.append(fill)
                made.append(fill)
            elif p.bars_seen + 1 >= self.ttl_bars:
                self.cancelled += 1  # TTL: wygasa po ttl świecach bez fillu
            else:
                p.bars_seen += 1
                still.append(p)
        self.pending = still
        return made

    def cancel_all(self) -> int:
        n = len(self.pending)
        self.cancelled += n
        self.pending.clear()
        return n


class TestnetClient:
    """Binance Spot Testnet (DEMO) — prawdziwe zlecenia, wirtualne pieniądze.

    Klucze: env BINANCE_TESTNET_KEY / BINANCE_TESTNET_SECRET
    (testnet.binance.vision → załóż darmowe konto demo na GitHubie projektu
    binance/binance-spot-testnet). CCXT: `set_sandbox_mode(True)`.
    Bez kluczy: RuntimeError → stack spada na MakerBroker.
    """

    def __init__(self, api_key: "str | None" = None, secret: "str | None" = None):
        key = api_key or os.environ.get("BINANCE_TESTNET_KEY")
        sec = secret or os.environ.get("BINANCE_TESTNET_SECRET")
        if not (key and sec):
            raise RuntimeError(
                "brak kluczy testnet (BINANCE_TESTNET_KEY/_SECRET); "
                "użyj MakerBroker albo ustaw env"
            )
        import ccxt

        self.ex = ccxt.binance(
            {"apiKey": key, "secret": sec, "enableRateLimit": True, "options": {"defaultType": "spot"}}
        )
        self.ex.set_sandbox_mode(True)

    def market(self, symbol: str, side: str, qty: float) -> dict:
        """Zlecenie market na testnecie. side: 'buy' | 'sell'."""
        return self.ex.create_order(symbol, "market", side, qty)

    def balances(self) -> dict:
        b = self.ex.fetch_balance()
        return {c: b[c]["free"] for c in ("BTC", "USDT") if c in b}

    def price(self, symbol: str = "BTC/USDT") -> float:
        return float(self.ex.fetch_ticker(symbol)["last"])
