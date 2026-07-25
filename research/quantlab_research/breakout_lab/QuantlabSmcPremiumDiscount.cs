// QuantlabSmcPremiumDiscount — przejrzysty cBot z NASZA regula SMC
// premium/discount + geometria wyjsc wzorowana na Smart_Trade P_D
// (ATR-skalowana). Kazda linia jawna — zero szyfrowania.
//
// ============================================================================
// !! UWAGA — TA REGULA NIE MA POTWIERDZONEJ PRZEWAGI (stan 2026-07-25) !!
//
// Wczesniejszy naglowek tego pliku reklamowal wyniki, ktore ZOSTALY WYCOFANE:
// "+25.7R US500 / +57.3R XAUUSD, bije 10/10 seedow" i "mapa odpornosci
// 2022-2026" pochodzily sprzed naprawy look-aheadu (PR #53) i nie sa wiazace.
//
// Co pokazuja aktualne pomiary (docs/DECISIONS.md, PR #57 i #58):
//  - DSR z licznikiem prob (rodzina 27 wariantow PREM x DISC x ATRM):
//      okno 2024-2026 (to samo, na ktorym dobierano progi): DSR 0.98,
//      HOLDOUT 2022-2023 (progow tam nie dobierano): 1/27 wariantow dodatnich,
//      mediana rodziny -7.6R, DSR tego wariantu 0.039.
//    Czyli nadwyzka nad losowymi byla wlasnoscia OKNA, nie reguly.
//  - test na samym 2026 (uczenie I-IV, ocena V-VII): regula -4.2R przy
//    26 transakcjach, gorzej niz mediana kontroli losowej.
//  - osiem przejrzystych regul (metronom, wybicie, ekstremum, SMC, z filtrem
//    zmiennosci i bez) sprawdzonych na 2026: ZADNA nie bije losowej na tescie.
//
// Wniosek: ten plik zostaje jako NARZEDZIE BADAWCZE (parytet implementacji
// z silnikiem `smc_tick_control.py`) i jako RAMIE KONTROLNE forward-testu —
// przejrzysta geometria z jawnym, nieuprzywilejowanym wejsciem. NIE jest
// kandydatem do realnych pieniedzy. Do nadzoru konta uzyj
// QuantlabRiskSupervisor.cs (ten sam katalog).
// ============================================================================
//
// REGULA (opis techniczny, bez roszczenia o przewage):
//
// REGULA WEJSCIA (ocena na ZAMKNIECIU bara H1):
//   pos4 = polozenie biezacej ceny w zakresie OSTATNIEGO ZAMKNIETEGO bara 4H
//   SELL: pos4 > 0.70 ORAZ ostatni zamkniety dzien spadkowy
//   BUY : pos4 < 0.30
//   filtr: ATR14(H1) > mediana ATR z ostatnich 500 barow H1 (min 100)
// WYJSCIA (per tick):
//   SL poczatkowy = 14.6 x ATR(wejscia); TP = 14.6 x ATR (1R);
//   po zysku >= 2.49 x ATR (long) / 2.00 x ATR (short): SL skacze na
//   peak -/+ 1.71 x ATR i dalej traili w STALYM dystansie (tylko poprawia).
//   Trailing rusza DOPIERO po progu BE (jak w Smart_Trade). Brak flat-overnight
//   (pozycje wielodniowe; swap placi/otrzymuje konto).
//
// RYZYKO — NIE ZWIEKSZAC BEZMYSLNIE: win rate tej reguly to ~93% (stopy
// realnie strzelaja: 43/603 pelnych strat, serie do 4 z rzedu). Zmierzone
// max DD przy sekwencyjnym skladaniu (XAUUSD 2024-2026):
//   risk 3% -> DD -19% | 5% -> -30% | 10% -> -53% | 17.7% -> -76%.
// 17.7% Smart_Trade'a bylo utrzymywalne TYLKO przy jego ~100% wr. Domyslnie 3%.
//
// PROTOKOL: (1) backtest tikowy w cTrader (XAUUSD i US500, 2024+) i porownanie
// z silnikiem badawczym (test parzystosci implementacji — lekcja Areny:
// roznice implementacyjne potrafia odwrocic znak); (2) forward-demo >= 4 tyg.;
// (3) dopiero potem rozmowa o realnych pieniadzach.

using System;
using System.Collections.Generic;
using System.Linq;
using cAlgo.API;
using cAlgo.API.Indicators;
using cAlgo.API.Internals;

namespace cAlgo.Robots
{
    [Robot(AccessRights = AccessRights.None, TimeZone = TimeZones.UTC)]
    public class QuantlabSmcPremiumDiscount : Robot
    {
        [Parameter("Prog premium (SELL)", DefaultValue = 0.70, MinValue = 0.5, MaxValue = 0.95, Group = "Sygnal")]
        public double Premium { get; set; }
        [Parameter("Prog discount (BUY)", DefaultValue = 0.30, MinValue = 0.05, MaxValue = 0.5, Group = "Sygnal")]
        public double Discount { get; set; }
        [Parameter("ATR okres (H1)", DefaultValue = 14, MinValue = 2, Group = "Sygnal")]
        public int AtrPeriod { get; set; }
        [Parameter("Okno mediany ATR", DefaultValue = 500, MinValue = 50, Group = "Sygnal")]
        public int AtrMedianWindow { get; set; }
        [Parameter("SELL wymaga spadkowego D-1", DefaultValue = true, Group = "Sygnal")]
        public bool SellNeedsDownDay { get; set; }

        [Parameter("SL (xATR)", DefaultValue = 14.6, MinValue = 1.0, Group = "Wyjscie")]
        public double SlAtr { get; set; }
        [Parameter("BE trigger long (xATR)", DefaultValue = 2.49, MinValue = 0.1, Group = "Wyjscie")]
        public double BeTrigLongAtr { get; set; }
        [Parameter("BE trigger short (xATR)", DefaultValue = 2.00, MinValue = 0.1, Group = "Wyjscie")]
        public double BeTrigShortAtr { get; set; }
        [Parameter("Trailing (xATR)", DefaultValue = 1.71, MinValue = 0.1, Group = "Wyjscie")]
        public double TrailAtr { get; set; }
        [Parameter("TP (xATR, 0=brak)", DefaultValue = 14.6, MinValue = 0.0, Group = "Wyjscie")]
        public double TpAtr { get; set; }

        [Parameter("Ryzyko na trade (%)", DefaultValue = 3.0, MinValue = 0.25, MaxValue = 10.0, Group = "Ryzyko")]
        public double RiskPct { get; set; }
        [Parameter("Max jednoczesnych pozycji", DefaultValue = 2, MinValue = 1, MaxValue = 4, Group = "Ryzyko")]
        public int MaxPositions { get; set; }
        [Parameter("Max wolumen (jednostki)", DefaultValue = 500, MinValue = 1, Group = "Ryzyko")]
        public double MaxUnits { get; set; }

        private const string Label = "QuantlabSmcPD";
        private Bars _h1, _h4, _d1;
        private AverageTrueRange _atr;
        private readonly List<double> _atrHist = new List<double>();
        private DateTime _lastH1 = DateTime.MinValue;
        private readonly Dictionary<long, PosState> _state = new Dictionary<long, PosState>();

        private class PosState
        {
            public double AtrEntry;
            public double Peak;
            public bool BeDone;
        }

        protected override void OnStart()
        {
            _h1 = MarketData.GetBars(TimeFrame.Hour);
            _h4 = MarketData.GetBars(TimeFrame.Hour4);
            _d1 = MarketData.GetBars(TimeFrame.Daily);
            // WilderSmoothing = alpha 1/n — zgodnie z silnikiem badawczym
            // (ewm(alpha=1/14)); Exponential (2/(n+1)) dawalby inny filtr ATR
            _atr = Indicators.AverageTrueRange(_h1, AtrPeriod, MovingAverageType.WilderSmoothing);
            Positions.Closed += a => { if (a.Position.Label == Label) _state.Remove(a.Position.Id); };
        }

        protected override void OnTick()
        {
            ManagePositions();
            var t = _h1.OpenTimes.LastValue;
            if (t != _lastH1)
            {
                _lastH1 = t;
                OnH1Closed();
            }
        }

        private double AtrMedian()
        {
            if (_atrHist.Count < Math.Min(100, AtrMedianWindow)) return double.NaN;
            var s = _atrHist.OrderBy(x => x).ToList();
            int n = s.Count;
            return n % 2 == 1 ? s[n / 2] : 0.5 * (s[n / 2 - 1] + s[n / 2]);
        }

        private void OnH1Closed()
        {
            // ostatni ZAMKNIETY bar H1 = Last(1) (LastValue to bar wlasnie otwarty)
            double atrNow = _atr.Result.Last(1);
            if (double.IsNaN(atrNow) || atrNow <= 0) return;
            _atrHist.Add(atrNow);
            if (_atrHist.Count > AtrMedianWindow) _atrHist.RemoveAt(0);

            if (Positions.Count(p => p.Label == Label) >= MaxPositions) return;
            double med = AtrMedian();
            if (double.IsNaN(med) || atrNow < med) return;   // filtr zmiennosci

            // ostatni ZAMKNIETY bar 4H
            double hi4 = _h4.HighPrices.Last(1), lo4 = _h4.LowPrices.Last(1);
            double rng = hi4 - lo4;
            if (rng <= Symbol.TickSize) return;
            double pos4 = (Symbol.Bid - lo4) / rng;

            // ostatni ZAMKNIETY dzien vs poprzedni
            bool downDay = _d1.ClosePrices.Last(1) < _d1.ClosePrices.Last(2);

            if (pos4 > Premium && (!SellNeedsDownDay || downDay))
                Open(TradeType.Sell, atrNow);
            else if (pos4 < Discount)
                Open(TradeType.Buy, atrNow);
        }

        private void Open(TradeType side, double atrNow)
        {
            double slDist = SlAtr * atrNow;
            if (slDist <= 0) return;
            double riskDollars = Account.Equity * RiskPct / 100.0;
            double units = Math.Min(riskDollars / slDist, MaxUnits);
            double vol = Symbol.NormalizeVolumeInUnits(units, RoundingMode.Down);
            if (vol < Symbol.VolumeInUnitsMin) return;

            double slPips = slDist / Symbol.PipSize;
            double? tpPips = TpAtr > 0 ? (double?)(TpAtr * atrNow / Symbol.PipSize) : null;
            var res = ExecuteMarketOrder(side, SymbolName, vol, Label, slPips, tpPips);
            if (res.IsSuccessful)
                _state[res.Position.Id] = new PosState
                {
                    AtrEntry = atrNow,
                    Peak = side == TradeType.Buy ? Symbol.Bid : Symbol.Ask,
                    BeDone = false
                };
        }

        private void ManagePositions()
        {
            foreach (var p in Positions.Where(p => p.Label == Label).ToList())
            {
                PosState st;
                if (!_state.TryGetValue(p.Id, out st)) continue;
                double trail = TrailAtr * st.AtrEntry;

                if (p.TradeType == TradeType.Buy)
                {
                    double px = Symbol.Bid;
                    if (px > st.Peak) st.Peak = px;
                    if (!st.BeDone && (st.Peak - p.EntryPrice) >= BeTrigLongAtr * st.AtrEntry)
                        st.BeDone = true;
                    if (!st.BeDone) continue;      // trailing DOPIERO po progu BE
                    double sl = st.Peak - trail;
                    if ((p.StopLoss == null || sl > p.StopLoss.Value) && sl < px)
                        ModifyPosition(p, sl, p.TakeProfit);
                }
                else
                {
                    double px = Symbol.Ask;
                    if (px < st.Peak) st.Peak = px;
                    if (!st.BeDone && (p.EntryPrice - st.Peak) >= BeTrigShortAtr * st.AtrEntry)
                        st.BeDone = true;
                    if (!st.BeDone) continue;
                    double sl = st.Peak + trail;
                    if ((p.StopLoss == null || sl < p.StopLoss.Value) && sl > px)
                        ModifyPosition(p, sl, p.TakeProfit);
                }
            }
        }
    }
}
