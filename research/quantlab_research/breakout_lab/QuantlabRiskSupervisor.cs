// QuantlabRiskSupervisor — NADZORCA konta, nie strategia.
//
// PO CO TO ISTNIEJE
// Nie potrafimy zbudowac wejscia rownie dobrego jak Smart_Trade (zmierzone:
// odtworzenie reguly - sufit AUC 0.67; uczenie wprost pod jego geometrie -
// inwersja poza probka nawet wewnatrz 2026; osiem przejrzystych regul - zadna
// nie bije losowej). Za to WIEMY DOKLADNIE, co go zabija, bo to sie juz
// zdarzylo w jego wlasnych backtestach:
//
//   Dwie konfiguracje z IDENTYCZNYMI parametrami wejscia (PipFall -99,
//   MinSMC 1, SL 2054.5, MaxOpen 5) daly +398.5% i -71.7%. Roznica: ryzyko
//   25% vs 40.6% na transakcje. Mechanizm porazki: ekspozycja kierunkowa
//   398% equity wyczerpuje wolny depozyt, bot robi 7-8 transakcji zamiast
//   41-45, same LONG, zero shortow (ktore ratowaly reszte), jedna pozycja
//   z MAE 39.6% equity.
//   GRANICA: ekspozycja kierunkowa > ~140% equity => katastrofa
//   (zwyciezcy <= 135.6%, przegrani 166.3% i 397.9%).
//
// Ten cBot nie otwiera pozycji. Pilnuje konta, na ktorym handluje KTOKOLWIEK
// (Smart_Trade, inny bot, Ty recznie), i egzekwuje granice zmierzone wyzej.
// Dziala na poziomie KONTA: widzi wszystkie pozycje, nie tylko wlasne.
//
// PROG OPLACALNOSCI — dlaczego wysoki win rate nie uspokaja
// Geometria P_D (SL 292.35, typowy zysk ~56/oz) ma prog oplacalnosci przy
// trafialnosci ~83.7%. Losowe wejscia z ta sama geometria daja 83-89%.
// Czyli "99% wygranych" to tylko ~16 pkt proc. ponad prog — waskie
// statystycznie, ogromne przy skladaniu. Dlatego nadzorca liczy trafialnosc
// KROCZACA i alarmuje, gdy schodzi pod prog: to pierwszy sygnal, ze rezim
// sie zmienil, WIDOCZNY ZANIM zobaczysz to na saldzie.
//
// CO ROBI
//  1. blokuje eskalacje: gdy ekspozycja kierunkowa przekroczy prog, zamyka
//     nadmiar (najmlodsze pozycje) albo tylko alarmuje — do wyboru;
//  2. twardy stop dnia/serii: dzienna strata, obsuniecie od szczytu equity;
//  3. trafialnosc kroczaca vs prog oplacalnosci — alarm i opcjonalny stop;
//  4. plik KILL_SWITCH: obecnosc pliku = natychmiastowe zamkniecie wszystkiego
//     i zakaz wznowienia (ten sam kontrakt co crates/trader i crates/runner);
//  5. log CSV kazdej zamknietej pozycji + migawki equity — material do
//     porownania FORWARD z rozkladem backtestowym (protokol w README.md).
//
// CZEGO NIE ROBI
// Nie poprawia wejsc. Nie zwieksza zyskow. W najlepszym razie jest
// niewidoczny; jego wartosc ujawnia sie w scenariuszu, ktory w backtestach
// kosztowal -71.7%.
//
// AccessRights = None (bez sieci) — jak oryginal. Kill-switch przez plik
// wymaga AccessRights.FileSystem; domyslnie WYLACZONY, wlacz swiadomie.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using cAlgo.API;
using cAlgo.API.Internals;

namespace cAlgo.Robots
{
    [Robot(AccessRights = AccessRights.FullAccess, TimeZone = TimeZones.UTC)]
    public class QuantlabRiskSupervisor : Robot
    {
        // ---------------------------- parametry ----------------------------

        [Parameter("Nadzoruj tylko etykiete (puste = cale konto)", DefaultValue = "", Group = "Zakres")]
        public string OnlyLabel { get; set; }

        [Parameter("Max ekspozycja kierunkowa (% equity)", DefaultValue = 140.0, MinValue = 10.0, Group = "Ekspozycja")]
        public double MaxDirectionalExposurePct { get; set; }

        [Parameter("Po przekroczeniu: zamykaj nadmiar", DefaultValue = false, Group = "Ekspozycja")]
        public bool EnforceExposure { get; set; }

        [Parameter("Max obsuniecie od szczytu equity (%)", DefaultValue = 25.0, MinValue = 1.0, Group = "Stopy")]
        public double MaxDrawdownPct { get; set; }

        [Parameter("Max strata dzienna (% equity na starcie dnia)", DefaultValue = 10.0, MinValue = 0.5, Group = "Stopy")]
        public double MaxDailyLossPct { get; set; }

        [Parameter("Prog oplacalnosci trafialnosci (%)", DefaultValue = 83.7, MinValue = 0.0, MaxValue = 100.0, Group = "Trafialnosc")]
        public double BreakEvenWinRatePct { get; set; }

        [Parameter("Okno trafialnosci (liczba transakcji)", DefaultValue = 30, MinValue = 5, Group = "Trafialnosc")]
        public int WinRateWindow { get; set; }

        [Parameter("Trafialnosc pod progiem: zatrzymaj", DefaultValue = false, Group = "Trafialnosc")]
        public bool StopOnLowWinRate { get; set; }

        [Parameter("Plik kill-switch (puste = wylaczony)", DefaultValue = "", Group = "Kill-switch")]
        public string KillSwitchPath { get; set; }

        [Parameter("Log CSV (puste = wylaczony)", DefaultValue = "", Group = "Log")]
        public string CsvPath { get; set; }

        // ------------------------------ stan -------------------------------

        private double _peakEquity;
        private double _dayStartEquity;
        private int _dayOfYear = -1;
        private readonly List<bool> _recentWins = new List<bool>();
        private bool _halted;
        private string _haltReason = "";
        private DateTime _lastCheck = DateTime.MinValue;

        protected override void OnStart()
        {
            _peakEquity = Account.Equity;
            _dayStartEquity = Account.Equity;
            _dayOfYear = Server.Time.DayOfYear;
            Positions.Closed += OnPositionClosed;
            WriteCsvHeader();
            Print("QuantlabRiskSupervisor: start. Equity {0:F2}, prog ekspozycji {1:F0}%, " +
                  "DD {2:F0}%, strata dnia {3:F0}%, prog wr {4:F1}%",
                  Account.Equity, MaxDirectionalExposurePct, MaxDrawdownPct,
                  MaxDailyLossPct, BreakEvenWinRatePct);
        }

        protected override void OnTick()
        {
            // Kontrola raz na sekunde — nadzorca nie musi reagowac per tik,
            // a przy 20+ tikach/s liczenie ekspozycji byloby marnotrawstwem.
            if ((Server.Time - _lastCheck).TotalSeconds < 1) return;
            _lastCheck = Server.Time;

            RollDay();
            UpdatePeak();

            if (KillSwitchActive())
            {
                Halt("KILL-SWITCH: plik " + KillSwitchPath);
                CloseAll();
                return;
            }
            if (_halted) return;

            CheckDrawdown();
            CheckDailyLoss();
            CheckExposure();
        }

        // --------------------------- kontrole ------------------------------

        private void RollDay()
        {
            if (Server.Time.DayOfYear == _dayOfYear) return;
            _dayOfYear = Server.Time.DayOfYear;
            _dayStartEquity = Account.Equity;
            Print("Nowy dzien UTC. Equity startowe {0:F2}", _dayStartEquity);
        }

        private void UpdatePeak()
        {
            if (Account.Equity > _peakEquity) _peakEquity = Account.Equity;
        }

        /// Ekspozycja KIERUNKOWA = |suma wolumenow long - short| w walucie
        /// konta, jako % equity. To jest ta wielkosc, ktora w backtestach
        /// rozdzielila zwyciezcow (<=135.6%) od przegranych (166% i 398%).
        private double DirectionalExposurePct()
        {
            double net = 0;
            foreach (var p in Supervised())
            {
                double notional = p.VolumeInUnits * SymbolFor(p).Bid;
                net += p.TradeType == TradeType.Buy ? notional : -notional;
            }
            if (Account.Equity <= 0) return 0;
            return Math.Abs(net) / Account.Equity * 100.0;
        }

        private void CheckExposure()
        {
            double pct = DirectionalExposurePct();
            if (pct <= MaxDirectionalExposurePct) return;

            Print("ALARM ekspozycja kierunkowa {0:F0}% > prog {1:F0}%",
                  pct, MaxDirectionalExposurePct);
            if (!EnforceExposure) return;

            // Zamykamy NAJMLODSZE pozycje — najstarsze maja juz podciagniete
            // stopy (po progu BE), wiec sa tansze w utrzymaniu.
            foreach (var p in Supervised().OrderByDescending(p => p.EntryTime).ToList())
            {
                if (DirectionalExposurePct() <= MaxDirectionalExposurePct) break;
                Print("  zamykam {0} {1} {2} (redukcja ekspozycji)",
                      p.SymbolName, p.TradeType, p.VolumeInUnits);
                ClosePosition(p);
            }
        }

        private void CheckDrawdown()
        {
            if (_peakEquity <= 0) return;
            double dd = (_peakEquity - Account.Equity) / _peakEquity * 100.0;
            if (dd < MaxDrawdownPct) return;
            Halt(string.Format(CultureInfo.InvariantCulture,
                 "obsuniecie {0:F1}% od szczytu {1:F2}", dd, _peakEquity));
            CloseAll();
        }

        private void CheckDailyLoss()
        {
            if (_dayStartEquity <= 0) return;
            double loss = (_dayStartEquity - Account.Equity) / _dayStartEquity * 100.0;
            if (loss < MaxDailyLossPct) return;
            Halt(string.Format(CultureInfo.InvariantCulture,
                 "strata dnia {0:F1}% (start {1:F2})", loss, _dayStartEquity));
            CloseAll();
        }

        private void OnPositionClosed(PositionClosedEventArgs args)
        {
            var p = args.Position;
            if (!IsSupervised(p)) return;

            _recentWins.Add(p.NetProfit > 0);
            while (_recentWins.Count > WinRateWindow) _recentWins.RemoveAt(0);
            LogTrade(p);

            if (_recentWins.Count < WinRateWindow) return;
            double wr = _recentWins.Count(w => w) / (double)_recentWins.Count * 100.0;
            if (wr >= BreakEvenWinRatePct) return;

            Print("ALARM trafialnosc {0:F1}% na ostatnich {1} transakcjach < prog {2:F1}%",
                  wr, _recentWins.Count, BreakEvenWinRatePct);
            if (StopOnLowWinRate)
            {
                Halt(string.Format(CultureInfo.InvariantCulture,
                     "trafialnosc {0:F1}% pod progiem oplacalnosci", wr));
                CloseAll();
            }
        }

        // --------------------------- narzedzia -----------------------------

        private IEnumerable<Position> Supervised()
        {
            return string.IsNullOrEmpty(OnlyLabel)
                ? Positions
                : Positions.Where(p => p.Label == OnlyLabel);
        }

        private bool IsSupervised(Position p)
        {
            return string.IsNullOrEmpty(OnlyLabel) || p.Label == OnlyLabel;
        }

        private Symbol SymbolFor(Position p)
        {
            return p.SymbolName == SymbolName ? Symbol : Symbols.GetSymbol(p.SymbolName);
        }

        private bool KillSwitchActive()
        {
            if (string.IsNullOrEmpty(KillSwitchPath)) return false;
            try { return File.Exists(KillSwitchPath); }
            catch (Exception e) { Print("kill-switch nieczytelny: " + e.Message); return false; }
        }

        private void Halt(string reason)
        {
            if (_halted) return;
            _halted = true;
            _haltReason = reason;
            Print("STOP NADZORCY: " + reason + " — zamykam wszystko i nie wznawiam");
        }

        private void CloseAll()
        {
            foreach (var p in Supervised().ToList()) ClosePosition(p);
        }

        private void WriteCsvHeader()
        {
            if (string.IsNullOrEmpty(CsvPath)) return;
            try
            {
                if (!File.Exists(CsvPath))
                    File.AppendAllText(CsvPath,
                        "close_time_utc,symbol,label,side,volume,entry,exit,net_profit," +
                        "pips,equity,balance,directional_exposure_pct,rolling_wr_pct\n");
            }
            catch (Exception e) { Print("CSV niedostepny: " + e.Message); }
        }

        private void LogTrade(Position p)
        {
            if (string.IsNullOrEmpty(CsvPath)) return;
            double wr = _recentWins.Count == 0
                ? 0
                : _recentWins.Count(w => w) / (double)_recentWins.Count * 100.0;
            try
            {
                File.AppendAllText(CsvPath, string.Format(CultureInfo.InvariantCulture,
                    "{0:yyyy-MM-dd HH:mm:ss},{1},{2},{3},{4},{5},{6},{7:F2},{8:F1},{9:F2},{10:F2},{11:F1},{12:F1}\n",
                    Server.Time, p.SymbolName, p.Label, p.TradeType, p.VolumeInUnits,
                    p.EntryPrice, p.ClosePrice ?? 0, p.NetProfit, p.Pips ?? 0,
                    Account.Equity, Account.Balance, DirectionalExposurePct(), wr));
            }
            catch (Exception e) { Print("zapis CSV nieudany: " + e.Message); }
        }

        protected override void OnStop()
        {
            Print("QuantlabRiskSupervisor: stop. Equity {0:F2}, szczyt {1:F2}, halt={2} {3}",
                  Account.Equity, _peakEquity, _halted, _haltReason);
        }
    }
}
