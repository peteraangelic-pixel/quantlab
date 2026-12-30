"""Uczciwy backtester tickowy (Etap 1).

Zasady uczciwości (każda ma test w research/tests/test_backtest.py):

1. Wypełnienia po PRZECIWNEJ stronie księgi: kupno po ask, sprzedaż po bid.
   Spread pochodzi z danych tick-po-ticku — nigdy nie jest stały.
2. Latencja: zlecenie wydane po ticku t wypełnia się najwcześniej na
   PIERWSZYM ticku o recv_ts_ms >= t + latency_ms. Strategia nigdy nie
   handluje po cenie, którą właśnie zobaczyła.
3. Poślizg zawsze NIEKORZYSTNY: kupno po ask + slippage, sprzedaż po
   bid - slippage. Parametr z góry pesymistyczny; kalibracja dopiero
   z porównania live vs backtest (Etap 6).
4. Prowizja per lot per strona (Pepperstone Razor: 3.5 USD → 7 USD
   round-trip na lot FX/metali).
5. Wycena otwartej pozycji po stronie LIKWIDACJI: long po bid, short po
   ask — equity zawsze mówi "ile bym dostał, zamykając teraz".

PnL i prowizja są w walucie kwotowanej instrumentu (dla *USD — w USD).

Strategia = zwykła funkcja `(tick: dict, position_lots: float) -> float | None`
zwracająca DOCELOWĄ pozycję w lotach (None = bez zmian). Nowa decyzja
zastępuje niewykonaną poprzednią (cancel-replace) — tak jak market order
anulowany i wysłany ponownie.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import polars as pl

Strategy = Callable[[dict, float], "float | None"]


@dataclass(frozen=True)
class InstrumentSpec:
    """Parametry kontraktu. Wartości do weryfikacji w cTrader → Symbol Info;
    prowizja wg cennika Pepperstone Razor (spread-only tam, gdzie 0)."""

    symbol: str
    contract_size: float  # jednostek bazowych na 1 lot
    commission_per_lot_side: float  # w walucie kwotowanej instrumentu


SPECS: dict[str, InstrumentSpec] = {
    "XAUUSD": InstrumentSpec("XAUUSD", 100.0, 3.5),  # 100 oz/lot
    "EURUSD": InstrumentSpec("EURUSD", 100_000.0, 3.5),
    # Uwaga: kwotowanie w JPY, prowizja 3.5 USD przeliczona po ~150 (przybliżenie).
    "USDJPY": InstrumentSpec("USDJPY", 100_000.0, 525.0),
    "US500": InstrumentSpec("US500", 10.0, 0.0),  # indeksy: spread-only
    "NAS100": InstrumentSpec("NAS100", 10.0, 0.0),
    "XTIUSD": InstrumentSpec("XTIUSD", 100.0, 0.0),  # 100 bbl/lot, spread-only
    "BTCUSD": InstrumentSpec("BTCUSD", 1.0, 0.0),  # 1 BTC/lot, spread-only
}


@dataclass(frozen=True)
class ExecParams:
    """Model wykonania. Domyślne wartości celowo pesymistyczne."""

    latency_ms: int = 150
    slippage: float = 0.0  # w jednostkach ceny, dokładany zawsze niekorzystnie


@dataclass
class Result:
    """Wynik przebiegu: wypełnienia, krzywa equity, podsumowanie."""

    fills: pl.DataFrame
    equity: pl.DataFrame
    summary: dict = field(default_factory=dict)


def run(
    ticks: Iterable[dict],
    strategy: Strategy,
    spec: InstrumentSpec,
    exec_params: ExecParams = ExecParams(),
    force_close: bool = True,
    record: bool = True,
) -> Result:
    """Przebieg backtestu na strumieniu ticków JEDNEGO symbolu.

    `ticks` — iterowalne dict-y z kluczami recv_ts_ms, bid, ask (jak wiersze
    z ticks.load_ticks().iter_rows(named=True) lub replay.replay()).
    Kolejność w każdym ticku: aktualizacja księgi → wykonanie zaległego
    zlecenia → wycena equity → decyzja strategii.

    record=False pomija budowę DataFrame'ów fills/equity (summary liczone
    strumieniowo, identyczne) — tani tryb do masowych ewaluacji (ewolucja).
    """
    cash = 0.0
    position = 0.0  # w lotach, ujemna = short
    bid: float | None = None
    ask: float | None = None
    # Zaległe zlecenie: (najwcześniejszy czas wykonania, docelowa pozycja).
    pending: tuple[int, float] | None = None

    fills_ts: list[int] = []
    fills_lots: list[float] = []
    fills_price: list[float] = []
    fills_commission: list[float] = []
    fills_half_spread: list[float] = []
    eq_ts: list[int] = []
    eq_val: list[float] = []
    last_ts: int | None = None

    # Agregaty summary liczone strumieniowo — identyczne przy record=False.
    n_fills = 0
    commission_total = 0.0
    volume_lots = 0.0
    spread_cost = 0.0
    eq_last = 0.0
    peak = -float("inf")
    max_dd = 0.0

    def execute(ts: int, target: float) -> None:
        nonlocal cash, position, n_fills, commission_total, volume_lots, spread_cost
        delta = target - position
        if delta == 0.0:
            return
        price = (ask + exec_params.slippage) if delta > 0 else (bid - exec_params.slippage)
        units = delta * spec.contract_size
        commission = abs(delta) * spec.commission_per_lot_side
        cash -= units * price + commission
        position = target
        n_fills += 1
        commission_total += commission
        volume_lots += abs(delta)
        spread_cost += abs(delta) * spec.contract_size * (ask - bid) / 2.0
        if record:
            fills_ts.append(ts)
            fills_lots.append(delta)
            fills_price.append(price)
            fills_commission.append(commission)
            fills_half_spread.append((ask - bid) / 2.0)

    def mark(ts: int) -> float:
        nonlocal eq_last, peak, max_dd
        if position > 0:
            eq_last = cash + position * spec.contract_size * bid
        elif position < 0:
            eq_last = cash + position * spec.contract_size * ask
        else:
            eq_last = cash
        peak = max(peak, eq_last)
        max_dd = max(max_dd, peak - eq_last)
        if record:
            eq_ts.append(ts)
            eq_val.append(eq_last)
        return eq_last

    for tick in ticks:
        ts = tick["recv_ts_ms"]
        last_ts = ts
        if tick.get("bid") is not None:
            bid = tick["bid"]
        if tick.get("ask") is not None:
            ask = tick["ask"]
        if bid is None or ask is None:
            continue  # księga jeszcze niekompletna

        if pending is not None and ts >= pending[0]:
            execute(ts, pending[1])
            pending = None

        mark(ts)

        target = strategy(tick, position)
        if target is not None:
            if target == position:
                # Powrót do stanu bieżącego = ANULOWANIE zlecenia w locie.
                # Bez tego strategia, która się rozmyśliła, i tak dostawała
                # wypełnienie (zawyżony obrót, a więc i koszty).
                pending = None
            elif pending is None or pending[1] != target:
                # Nowa decyzja zastępuje niewykonaną poprzednią (cancel-replace),
                # ale ponowienie IDENTYCZNEGO celu nie resetuje zegara latencji —
                # inaczej strategia powtarzająca cel na gęstych tickach nigdy
                # nie doczekałaby się wypełnienia.
                pending = (ts + exec_params.latency_ms, target)

    if force_close and position != 0.0 and bid is not None and ask is not None:
        execute(last_ts, 0.0)
        mark(last_ts)

    fills = pl.DataFrame(
        {
            "ts_ms": fills_ts,
            "lots": fills_lots,
            "price": fills_price,
            "commission": fills_commission,
            "half_spread": fills_half_spread,
        },
        schema={
            "ts_ms": pl.Int64,
            "lots": pl.Float64,
            "price": pl.Float64,
            "commission": pl.Float64,
            "half_spread": pl.Float64,
        },
    )
    equity = pl.DataFrame(
        {"ts_ms": eq_ts, "equity": eq_val},
        schema={"ts_ms": pl.Int64, "equity": pl.Float64},
    )

    # Koszt spreadu = |wolumen| * połowa spreadu w chwili wypełnienia
    # (odchylenie ceny wypełnienia od mid), + zadany poślizg.
    net_pnl = eq_last
    slippage_cost = volume_lots * spec.contract_size * exec_params.slippage
    return Result(
        fills=fills,
        equity=equity,
        summary={
            "net_pnl": net_pnl,
            "commission": commission_total,
            "spread_cost": spread_cost,
            "slippage_cost": slippage_cost,
            "gross_pnl": net_pnl + commission_total + spread_cost + slippage_cost,
            "n_fills": n_fills,
            "volume_lots": volume_lots,
            "max_drawdown": max_dd,
        },
    )
