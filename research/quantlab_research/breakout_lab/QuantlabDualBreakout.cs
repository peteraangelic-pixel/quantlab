// QuantlabDualBreakout — przejrzysty cBot momentum dwukierunkowy dla cTrader.
//
// Filozofia (z projektu quantlab): jedyna wlasciwosc, ktora przezyla uczciwe
// testy tikowe, to WEJSCIE NA WYBICIU (kierunek) + WYJSCIE TRAILINGIEM
// (obcinanie strat, jazda z trendem). Grid/martyngal i skalping na m1 obalone
// (spread + margin je zjadaja). Ten bot:
//   - wchodzi long na wybiciu gornego kanalu Donchiana, short na dolnym
//     (dziala i na wzrostach, i na spadkach),
//   - liczy stop i trailing w jednostkach ATR z chwili wejscia,
//   - dobiera wolumen frakcja ryzyka (RiskPct% equity na dystansie SL) z CAPem,
//   - domyka wszystko na koniec sesji (bez swapa i luk nocnych),
//   - opcjonalny fade-scalp w rezimie zakresu (ADX < prog) — DOMYSLNIE OFF.
//
// UWAGA: to NIE jest maszynka do drukowania pieniedzy. Uczciwy protokol na
// 19 miesiacach tikow XAUUSD (TRAIN->OOS->HOLDOUT->szum, PO kosztach):
// na SWIETYM holdoucie (10 nietknietych mies.) ~break-even (suma +2.6%,
// mediana miesiaca +0.1%, min -5.4%, brak zaorania, bije szum GBM 2/3).
// Przewaga NIEpotwierdzona (DSR by nie certyfikowal), ale najmniej zly wynik
// projektu. Dwie realne wlasciwosci: dwukierunkowosc (short zarabia w krachu:
// 2026-03/06 +5%) i kontrola ryzyka. Najlepiej testowal sie H1 z trzymaniem
// przez noc (FlatOvernight=false); tu domyslnie FlatOvernight=true (bezpiecznie,
// bez luk nocnych) - na forward-tescie DEMO sprobuj obu.
// Testuj na koncie DEMO min. 4 tygodnie zanim pomyslisz o realnych pieniadzach.
// RiskPct trzymaj 0.5-1.5, NIGDY 40-55 jak przeuczone sety z optymalizatora.
// Rekomendowana konfiguracja: SignalTf=Hour, Donchian=20, ATR=14, SL=2,
// Trail=2.5, BE trigger=1, Risk=1%, oba kierunki.

using System;
using System.Collections.Generic;
using System.Linq;
using cAlgo.API;
using cAlgo.API.Indicators;
using cAlgo.API.Internals;

namespace cAlgo.Robots
{
    [Robot(AccessRights = AccessRights.None, TimeZone = TimeZones.UTC)]
    public class QuantlabDualBreakout : Robot
    {
        // ---- sygnal ----
        [Parameter("Timeframe sygnalu", DefaultValue = "Hour", Group = "Sygnal")]
        public TimeFrame SignalTf { get; set; }
        [Parameter("Donchian N (bary)", DefaultValue = 20, MinValue = 3, Group = "Sygnal")]
        public int DonchianN { get; set; }
        [Parameter("ATR okres", DefaultValue = 14, MinValue = 2, Group = "Sygnal")]
        public int AtrPeriod { get; set; }
        [Parameter("Bufor wybicia (ATR)", DefaultValue = 0.0, MinValue = 0.0, Group = "Sygnal")]
        public double EntryBufferAtr { get; set; }
        [Parameter("Oba kierunki (long+short)", DefaultValue = true, Group = "Sygnal")]
        public bool BothSides { get; set; }

        // ---- wyjscie ----
        [Parameter("SL (ATR)", DefaultValue = 2.0, MinValue = 0.2, Group = "Wyjscie")]
        public double SlAtr { get; set; }
        [Parameter("Trailing (ATR)", DefaultValue = 2.5, MinValue = 0.2, Group = "Wyjscie")]
        public double TrailAtr { get; set; }
        [Parameter("Breakeven trigger (ATR)", DefaultValue = 1.0, MinValue = 0.0, Group = "Wyjscie")]
        public double BeTriggerAtr { get; set; }
        [Parameter("Breakeven lock (ATR)", DefaultValue = 0.1, MinValue = 0.0, Group = "Wyjscie")]
        public double BeLockAtr { get; set; }
        [Parameter("TP (ATR, 0=brak)", DefaultValue = 0.0, MinValue = 0.0, Group = "Wyjscie")]
        public double TpAtr { get; set; }

        // ---- ryzyko / sizing ----
        [Parameter("Ryzyko na trade (%)", DefaultValue = 1.0, MinValue = 0.05, MaxValue = 5.0, Group = "Ryzyko")]
        public double RiskPct { get; set; }
        [Parameter("Max wolumen (oz)", DefaultValue = 300, MinValue = 1, Group = "Ryzyko")]
        public double MaxOz { get; set; }
        [Parameter("Max jednoczesnych pozycji", DefaultValue = 1, MinValue = 1, Group = "Ryzyko")]
        public int MaxPositions { get; set; }
        [Parameter("Dzienny stop equity (%, 0=brak)", DefaultValue = 0.0, MinValue = 0.0, Group = "Ryzyko")]
        public double DailyEquityStopPct { get; set; }
        // Guardy konta zapozyczone ze zdekodowanego Smart_Trade_H4 (uzywaja ich
        // wszystkie zwycieskie sety Best). DOMYSLNIE OFF = rdzen tozsamy z tym,
        // co zwalidowal silnik breakout_lab. Wlaczaj swiadomie.
        [Parameter("Dzienny cel zysku (%, 0=brak)", DefaultValue = 0.0, MinValue = 0.0, Group = "Ryzyko")]
        public double DailyProfitTargetPct { get; set; }
        [Parameter("Trailing equity stop (%, 0=brak)", DefaultValue = 0.0, MinValue = 0.0, Group = "Ryzyko")]
        public double TrailingEquityStopPct { get; set; }

        // ---- filtry czasu ----
        [Parameter("Tylko sesja", DefaultValue = true, Group = "Sesja")]
        public bool SessionOnly { get; set; }
        [Parameter("Sesja start (UTC h)", DefaultValue = 7, MinValue = 0, MaxValue = 23, Group = "Sesja")]
        public int SessionStart { get; set; }
        [Parameter("Sesja koniec (UTC h)", DefaultValue = 21, MinValue = 1, MaxValue = 24, Group = "Sesja")]
        public int SessionEnd { get; set; }
        [Parameter("Flat na koniec sesji", DefaultValue = true, Group = "Sesja")]
        public bool FlatOvernight { get; set; }
        [Parameter("Cooldown po wyjsciu (bary)", DefaultValue = 1, MinValue = 0, Group = "Sesja")]
        public int CooldownBars { get; set; }

        // ---- scalp (opcja) ----
        [Parameter("Scalp fade w zakresie", DefaultValue = false, Group = "Scalp")]
        public bool ScalpEnabled { get; set; }
        [Parameter("Scalp ADX max", DefaultValue = 20.0, Group = "Scalp")]
        public double ScalpAdxMax { get; set; }
        [Parameter("Scalp rozciagniecie (ATR)", DefaultValue = 1.5, Group = "Scalp")]
        public double ScalpExtAtr { get; set; }
        [Parameter("Scalp EMA", DefaultValue = 20, MinValue = 2, Group = "Scalp")]
        public int ScalpEma { get; set; }
        [Parameter("Scalp TP (ATR)", DefaultValue = 0.6, Group = "Scalp")]
        public double ScalpTpAtr { get; set; }
        [Parameter("Scalp SL (ATR)", DefaultValue = 1.0, Group = "Scalp")]
        public double ScalpSlAtr { get; set; }
        [Parameter("Scalp ryzyko (%)", DefaultValue = 0.5, Group = "Scalp")]
        public double ScalpRiskPct { get; set; }

        private const string Label = "QuantlabDualBreakout";
        private Bars _bars;
        private AverageTrueRange _atr;
        private DirectionalMovementSystem _adx;
        private ExponentialMovingAverage _ema;
        private DateTime _lastBarTime = DateTime.MinValue;
        private int _cooldownBarsLeft = 0;
        private DateTime _dayAnchor = DateTime.MinValue;
        private double _dayStartEquity;
        private double _peakEquity;
        private bool _dayHalted = false;

        // stan pozycji po Id: ATR z wejscia + najlepsza cena (peak) + flaga BE
        private readonly Dictionary<long, PosState> _state = new Dictionary<long, PosState>();

        private class PosState
        {
            public double AtrEntry;
            public double Peak;
            public bool BeDone;
        }

        protected override void OnStart()
        {
            _bars = MarketData.GetBars(SignalTf);
            _atr = Indicators.AverageTrueRange(_bars, AtrPeriod, MovingAverageType.Exponential);
            _ema = Indicators.ExponentialMovingAverage(_bars.ClosePrices, ScalpEma);
            _adx = Indicators.DirectionalMovementSystem(_bars, 14);
            _dayAnchor = Server.Time.Date;
            _dayStartEquity = Account.Equity;
            _peakEquity = Account.Equity;
            Positions.Closed += OnPositionClosed;
        }

        private void OnPositionClosed(PositionClosedEventArgs args)
        {
            if (args.Position.Label == Label)
            {
                _state.Remove(args.Position.Id);
                _cooldownBarsLeft = CooldownBars;
            }
        }

        protected override void OnTick()
        {
            RollDay();
            ManagePositions();
            HandleSessionFlat();

            // detekcja nowego ZAMKNIETEGO bara na timeframe sygnalu
            var t = _bars.OpenTimes.LastValue;
            if (t != _lastBarTime)
            {
                _lastBarTime = t;
                if (_cooldownBarsLeft > 0) _cooldownBarsLeft--;
                OnSignalBar();
            }
        }

        private void RollDay()
        {
            if (Server.Time.Date != _dayAnchor)
            {
                _dayAnchor = Server.Time.Date;
                _dayStartEquity = Account.Equity;
                _dayHalted = false;
            }
            double eq = Account.Equity;
            if (eq > _peakEquity) _peakEquity = eq;
            if (_dayHalted) return;
            double dayPnlPct = (eq - _dayStartEquity) / _dayStartEquity * 100.0;
            // dzienny stop straty
            if (DailyEquityStopPct > 0 && dayPnlPct <= -DailyEquityStopPct)
            {
                CloseAll(); _dayHalted = true; return;
            }
            // dzienny cel zysku (jak Smart_Trade DailyProfitTarget)
            if (DailyProfitTargetPct > 0 && dayPnlPct >= DailyProfitTargetPct)
            {
                CloseAll(); _dayHalted = true; return;
            }
            // trailing equity stop (jak Smart_Trade TrailingEquityStop): halt na dzis
            if (TrailingEquityStopPct > 0 && _peakEquity > 0
                && (eq - _peakEquity) / _peakEquity * 100.0 <= -TrailingEquityStopPct)
            {
                CloseAll(); _dayHalted = true;
            }
        }

        private bool InSession()
        {
            if (!SessionOnly) return true;
            int h = Server.Time.Hour;
            var wd = Server.Time.DayOfWeek;
            bool weekday = wd != DayOfWeek.Saturday && wd != DayOfWeek.Sunday;
            return weekday && h >= SessionStart && h < SessionEnd;
        }

        private void HandleSessionFlat()
        {
            if (!FlatOvernight) return;
            int h = Server.Time.Hour;
            var wd = Server.Time.DayOfWeek;
            bool weekend = wd == DayOfWeek.Saturday || wd == DayOfWeek.Sunday;
            if ((SessionOnly && (h >= SessionEnd)) || weekend)
                CloseAll();
        }

        private void CloseAll()
        {
            foreach (var p in Positions.Where(p => p.Label == Label).ToList())
                ClosePosition(p);
        }

        private void OnSignalBar()
        {
            if (_dayHalted) return;
            // ostatni ZAMKNIETY bar to indeks LastValue-1? _bars.LastValue to
            // biezacy (otwarty) bar. Uzywamy Last(1) = ostatni zamkniety.
            int n = _bars.Count;
            if (n < DonchianN + AtrPeriod + 2) return;
            double atr = _atr.Result.Last(1);
            if (double.IsNaN(atr) || atr <= 0) return;
            if (!InSession()) return;
            if (Positions.Count(p => p.Label == Label) >= MaxPositions) return;
            if (_cooldownBarsLeft > 0) return;
            // nie otwieraj tuz przed zamknieciem sesji (flat by od razu zamknal)
            if (SessionOnly && FlatOvernight && Server.Time.Hour >= SessionEnd) return;

            double close = _bars.ClosePrices.Last(1);
            // kanal Donchiana z N barow PRZED ostatnim zamknietym (bez look-ahead)
            double hi = double.MinValue, lo = double.MaxValue;
            for (int k = 2; k <= DonchianN + 1; k++)
            {
                hi = Math.Max(hi, _bars.HighPrices.Last(k));
                lo = Math.Min(lo, _bars.LowPrices.Last(k));
            }
            double buf = EntryBufferAtr * atr;

            bool longSig = close > hi + buf;
            bool shortSig = BothSides && close < lo - buf;

            if (longSig)
                Open(TradeType.Buy, atr, SlAtr, TpAtr, RiskPct);
            else if (shortSig)
                Open(TradeType.Sell, atr, SlAtr, TpAtr, RiskPct);
            else if (ScalpEnabled && Positions.Count(p => p.Label == Label) < MaxPositions)
            {
                double adx = _adx.ADX.Last(1);
                if (!double.IsNaN(adx) && adx < ScalpAdxMax)
                {
                    double ext = close - _ema.Result.Last(1);
                    if (ext > ScalpExtAtr * atr)
                        Open(TradeType.Sell, atr, ScalpSlAtr, ScalpTpAtr, ScalpRiskPct);
                    else if (-ext > ScalpExtAtr * atr)
                        Open(TradeType.Buy, atr, ScalpSlAtr, ScalpTpAtr, ScalpRiskPct);
                }
            }
        }

        private void Open(TradeType side, double atr, double slAtrMult, double tpAtrMult, double riskPct)
        {
            double slDist = slAtrMult * atr;
            if (slDist <= 0) return;
            double riskDollars = Account.Equity * riskPct / 100.0;
            double units = riskDollars / slDist;                 // 1 oz: ruch $1 = $1
            units = Math.Min(units, MaxOz);
            double vol = Symbol.NormalizeVolumeInUnits(units, RoundingMode.Down);
            if (vol < Symbol.VolumeInUnitsMin) return;

            double slPips = slDist / Symbol.PipSize;
            double? tpPips = tpAtrMult > 0 ? (double?)(tpAtrMult * atr / Symbol.PipSize) : null;

            var res = ExecuteMarketOrder(side, SymbolName, vol, Label, slPips, tpPips);
            if (res.IsSuccessful)
            {
                var p = res.Position;
                _state[p.Id] = new PosState
                {
                    AtrEntry = atr,
                    Peak = side == TradeType.Buy ? Symbol.Bid : Symbol.Ask,
                    BeDone = false
                };
            }
        }

        private void ManagePositions()
        {
            foreach (var p in Positions.Where(p => p.Label == Label).ToList())
            {
                PosState st;
                if (!_state.TryGetValue(p.Id, out st)) continue;
                double atr = st.AtrEntry;

                if (p.TradeType == TradeType.Buy)
                {
                    double px = Symbol.Bid;
                    if (px > st.Peak) st.Peak = px;
                    // breakeven
                    if (!st.BeDone && (st.Peak - p.EntryPrice) >= BeTriggerAtr * atr)
                    {
                        double be = p.EntryPrice + BeLockAtr * atr;
                        if (p.StopLoss == null || be > p.StopLoss.Value)
                            ModifyPosition(p, be, p.TakeProfit);
                        st.BeDone = true;
                    }
                    // trailing
                    double trail = st.Peak - TrailAtr * atr;
                    if (p.StopLoss == null || trail > p.StopLoss.Value)
                    {
                        if (trail < px)  // SL musi byc ponizej ceny
                            ModifyPosition(p, trail, p.TakeProfit);
                    }
                }
                else
                {
                    double px = Symbol.Ask;
                    if (px < st.Peak) st.Peak = px;
                    if (!st.BeDone && (p.EntryPrice - st.Peak) >= BeTriggerAtr * atr)
                    {
                        double be = p.EntryPrice - BeLockAtr * atr;
                        if (p.StopLoss == null || be < p.StopLoss.Value)
                            ModifyPosition(p, be, p.TakeProfit);
                        st.BeDone = true;
                    }
                    double trail = st.Peak + TrailAtr * atr;
                    if (p.StopLoss == null || trail < p.StopLoss.Value)
                    {
                        if (trail > px)
                            ModifyPosition(p, trail, p.TakeProfit);
                    }
                }
            }
        }
    }
}
