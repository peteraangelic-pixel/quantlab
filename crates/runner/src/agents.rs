//! Archetypy agentów: trend follower (port 1:1 semantyki z
//! research/quantlab_research/strategies.py), bramka okien zmienności
//! (port kalendarza z vol_windows.py) i kontrola losowa. Czysta logika,
//! bez sieci — wszystko testowalne na syntetycznych tickach.

use std::collections::VecDeque;

use chrono::{DateTime, Datelike, Timelike, Utc};

/// Kalendarz okien zmienności per symbol (port WINDOWS z vol_windows.py).
/// Godziny UTC, dni ISO (1=pon…7=niedz). Okna mówią o CZASIE zmienności,
/// nigdy o kierunku (DECISIONS.md → „metronom zmienności").
pub fn in_vol_window(symbol: &str, ts_ms: i64) -> bool {
    let Some(dt) = DateTime::<Utc>::from_timestamp_millis(ts_ms) else {
        return false;
    };
    let h = dt.hour();
    let wd = dt.weekday().number_from_monday();
    let us_macro = (12..=15).contains(&h);
    let extra = match symbol {
        "USDJPY" => h == 7,
        "US500" | "NAS100" => (19..=21).contains(&h),
        "XTIUSD" => (h == 22 || h == 23) && wd == 7,
        "BTCUSD" => h == 1 || h == 2,
        _ => false,
    };
    us_macro || extra
}

/// Decyzja agenta: docelowa pozycja w jednostkach bazowych (podpisana);
/// None = bez zmiany.
pub trait Strategy: Send {
    fn on_tick(&mut self, ts_ms: i64, bid: f64, ask: f64, position: f64) -> Option<f64>;
}

#[derive(Debug, Clone)]
pub struct TrendParams {
    pub qty: f64,
    pub lookback_ms: i64,
    pub enter_bp: f64,
    pub trail_bp: f64,
    pub max_hold_ms: i64,
    pub cooldown_ms: i64,
    /// Wejścia tylko wewnątrz okien zmienności symbolu (wyjścia zawsze).
    pub gate_vol_windows: bool,
}

impl Default for TrendParams {
    fn default() -> Self {
        Self {
            qty: 1.0,
            lookback_ms: 10_000,
            enter_bp: 5.0,
            trail_bp: 5.0,
            max_hold_ms: 300_000,
            cooldown_ms: 30_000,
            gate_vol_windows: false,
        }
    }
}

/// Port trend_follower ze strategies.py: wejście w kierunku ruchu >=
/// enter_bp w oknie lookback_ms; wyjście trailing stopem trail_bp od
/// najkorzystniejszego mid albo po max_hold_ms; potem cooldown_ms pauzy.
pub struct TrendFollower {
    symbol: String,
    p: TrendParams,
    window: VecDeque<(i64, f64)>,
    peak: f64,
    entry_ts: i64,
    pause_until: i64,
}

impl TrendFollower {
    pub fn new(symbol: &str, p: TrendParams) -> Self {
        Self {
            symbol: symbol.to_string(),
            p,
            window: VecDeque::new(),
            peak: 0.0,
            entry_ts: 0,
            pause_until: 0,
        }
    }
}

impl Strategy for TrendFollower {
    fn on_tick(&mut self, ts: i64, bid: f64, ask: f64, position: f64) -> Option<f64> {
        let mid = (bid + ask) / 2.0;
        self.window.push_back((ts, mid));
        while self
            .window
            .front()
            .is_some_and(|(t, _)| *t < ts - self.p.lookback_ms)
        {
            self.window.pop_front();
        }

        if position == 0.0 {
            if ts < self.pause_until {
                return None;
            }
            if self.p.gate_vol_windows && !in_vol_window(&self.symbol, ts) {
                return None;
            }
            let reference = self.window.front()?.1;
            let mom_bp = (mid - reference) / reference * 1e4;
            if mom_bp.abs() >= self.p.enter_bp {
                self.peak = mid;
                self.entry_ts = ts;
                return Some(if mom_bp > 0.0 {
                    self.p.qty
                } else {
                    -self.p.qty
                });
            }
            return None;
        }

        let adverse_bp = if position > 0.0 {
            self.peak = self.peak.max(mid);
            (self.peak - mid) / mid * 1e4
        } else {
            self.peak = self.peak.min(mid);
            (mid - self.peak) / mid * 1e4
        };
        if adverse_bp >= self.p.trail_bp || ts - self.entry_ts >= self.p.max_hold_ms {
            self.pause_until = ts + self.p.cooldown_ms;
            return Some(0.0);
        }
        None
    }
}

/// Kontrola losowa (odpowiednik random_flipper): co interval_ms z prawd.
/// flip_prob losuje nową pozycję z {-qty, 0, +qty}. Zero informacji o
/// cenie → netto musi oscylować wokół -koszty. Xorshift64* zamiast crate
/// rand — determinizm przy tym samym seedzie.
pub struct RandomAgent {
    qty: f64,
    interval_ms: i64,
    flip_prob: f64,
    next_decision: i64,
    state: u64,
}

impl RandomAgent {
    pub fn new(qty: f64, interval_ms: i64, flip_prob: f64, seed: u64) -> Self {
        Self {
            qty,
            interval_ms,
            flip_prob,
            next_decision: 0,
            state: seed.max(1),
        }
    }

    fn next_u64(&mut self) -> u64 {
        let mut x = self.state;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        self.state = x;
        x.wrapping_mul(0x2545F4914F6CDD1D)
    }

    fn next_f64(&mut self) -> f64 {
        (self.next_u64() >> 11) as f64 / (1u64 << 53) as f64
    }
}

impl Strategy for RandomAgent {
    fn on_tick(&mut self, ts: i64, _bid: f64, _ask: f64, position: f64) -> Option<f64> {
        if ts < self.next_decision {
            return None;
        }
        self.next_decision = ts + self.interval_ms;
        if self.next_f64() >= self.flip_prob {
            return None;
        }
        let target = match self.next_u64() % 3 {
            0 => -self.qty,
            1 => 0.0,
            _ => self.qty,
        };
        if target == position {
            None
        } else {
            Some(target)
        }
    }
}

/// Prowizja per jednostka bazowa per strona (Pepperstone Razor:
/// 7 USD/lot round-trip; XAUUSD 1 lot = 100 oz → 0.035 USD/oz/stronę).
pub fn commission_per_unit_side(symbol: &str) -> f64 {
    match symbol {
        "XAUUSD" => 0.035,
        _ => 0.0,
    }
}

/// Papierowy portfel: kupno po ask, sprzedaż po bid (koszt spreadu w
/// cenie), prowizja per jednostka. Equity = cash + wartość likwidacyjna.
pub struct PaperBook {
    pub position: f64,
    pub cash: f64,
    pub trades: u32,
    commission_per_unit_side: f64,
}

impl PaperBook {
    pub fn new(commission_per_unit_side: f64) -> Self {
        Self {
            position: 0.0,
            cash: 0.0,
            trades: 0,
            commission_per_unit_side,
        }
    }

    pub fn trade_to(&mut self, target: f64, bid: f64, ask: f64) {
        let delta = target - self.position;
        if delta == 0.0 {
            return;
        }
        if delta > 0.0 {
            self.cash -= delta * ask + delta * self.commission_per_unit_side;
        } else {
            let d = -delta;
            self.cash += d * bid - d * self.commission_per_unit_side;
        }
        self.position = target;
        self.trades += 1;
    }

    pub fn equity(&self, bid: f64, ask: f64) -> f64 {
        let liquidation = if self.position >= 0.0 {
            self.position * bid
        } else {
            self.position * ask
        };
        self.cash + liquidation
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ts(h: u32, min: u32) -> i64 {
        // 2026-07-16 (czwartek) h:min UTC
        chrono::NaiveDate::from_ymd_opt(2026, 7, 16)
            .unwrap()
            .and_hms_opt(h, min, 0)
            .unwrap()
            .and_utc()
            .timestamp_millis()
    }

    #[test]
    fn okno_makro_usa_dla_wszystkich_symboli() {
        for sym in ["XAUUSD", "EURUSD", "USDJPY", "US500", "BTCUSD"] {
            assert!(in_vol_window(sym, ts(12, 0)), "{sym} 12 UTC");
            assert!(in_vol_window(sym, ts(15, 59)), "{sym} 15:59 UTC");
            assert!(!in_vol_window(sym, ts(16, 0)), "{sym} 16 UTC poza");
            assert!(!in_vol_window(sym, ts(3, 0)), "{sym} 3 UTC poza");
        }
    }

    #[test]
    fn wtorne_metronomy_per_symbol() {
        assert!(in_vol_window("USDJPY", ts(7, 30)));
        assert!(!in_vol_window("XAUUSD", ts(7, 30)));
        assert!(in_vol_window("NAS100", ts(20, 0)));
        assert!(in_vol_window("BTCUSD", ts(1, 30)));
        // Ropa: 22 UTC tylko w NIEDZIELĘ (2026-07-16 to czwartek).
        assert!(!in_vol_window("XTIUSD", ts(22, 0)));
        let sunday = chrono::NaiveDate::from_ymd_opt(2026, 7, 19)
            .unwrap()
            .and_hms_opt(22, 0, 0)
            .unwrap()
            .and_utc()
            .timestamp_millis();
        assert!(in_vol_window("XTIUSD", sunday));
    }

    #[test]
    fn trend_follower_wchodzi_z_ruchem_i_traili_wyjscie() {
        let mut tf = TrendFollower::new(
            "XAUUSD",
            TrendParams {
                qty: 1.0,
                lookback_ms: 5_000,
                enter_bp: 2.0,
                trail_bp: 2.0,
                max_hold_ms: 60_000,
                cooldown_ms: 10_000,
                gate_vol_windows: false,
            },
        );
        let t0 = ts(13, 0);
        // baza 3000.00, spread 0.2 → mid 3000.1
        assert_eq!(tf.on_tick(t0, 3000.0, 3000.2, 0.0), None);
        // +2 bp od 3000.1 to +0.60 → mid 3000.8 wystarcza
        let sig = tf.on_tick(t0 + 1000, 3000.7, 3000.9, 0.0);
        assert_eq!(sig, Some(1.0), "wejście long z ruchem w górę");
        // dalej w górę — peak rośnie, bez wyjścia
        assert_eq!(tf.on_tick(t0 + 2000, 3001.5, 3001.7, 1.0), None);
        // cofnięcie o >2 bp od peaku 3001.6 (0.7 USD) → wyjście
        let out = tf.on_tick(t0 + 3000, 3000.8, 3001.0, 1.0);
        assert_eq!(out, Some(0.0), "trailing stop zamyka");
        // cooldown: natychmiastowy nowy impuls jest ignorowany
        assert_eq!(tf.on_tick(t0 + 4000, 3002.0, 3002.2, 0.0), None);
    }

    #[test]
    fn trend_follower_wchodzi_short_i_wychodzi_po_czasie() {
        let mut tf = TrendFollower::new(
            "XAUUSD",
            TrendParams {
                qty: 2.0,
                lookback_ms: 5_000,
                enter_bp: 2.0,
                trail_bp: 50.0,
                max_hold_ms: 10_000,
                cooldown_ms: 0,
                gate_vol_windows: false,
            },
        );
        let t0 = ts(13, 0);
        tf.on_tick(t0, 3000.0, 3000.2, 0.0);
        let sig = tf.on_tick(t0 + 1000, 2999.0, 2999.2, 0.0);
        assert_eq!(sig, Some(-2.0), "wejście short z ruchem w dół");
        assert_eq!(tf.on_tick(t0 + 5000, 2999.0, 2999.2, -2.0), None);
        let out = tf.on_tick(t0 + 11_001, 2999.0, 2999.2, -2.0);
        assert_eq!(out, Some(0.0), "wyjście po max_hold_ms");
    }

    #[test]
    fn bramka_okien_blokuje_wejscie_poza_oknem_ale_nie_wyjscie() {
        let mut tf = TrendFollower::new(
            "XAUUSD",
            TrendParams {
                qty: 1.0,
                lookback_ms: 5_000,
                enter_bp: 2.0,
                trail_bp: 2.0,
                max_hold_ms: 10_000,
                cooldown_ms: 0,
                gate_vol_windows: true,
            },
        );
        // 3 UTC — poza oknem: duży ruch nie otwiera pozycji
        let t_out = ts(3, 0);
        tf.on_tick(t_out, 3000.0, 3000.2, 0.0);
        assert_eq!(tf.on_tick(t_out + 1000, 3005.0, 3005.2, 0.0), None);
        // 13 UTC — w oknie: to samo otwiera
        let t_in = ts(13, 0);
        tf.on_tick(t_in, 3000.0, 3000.2, 0.0);
        assert_eq!(tf.on_tick(t_in + 1000, 3005.0, 3005.2, 0.0), Some(1.0));
        // wyjście po czasie działa nawet gdyby okno się skończyło
        let out = tf.on_tick(t_in + 12_000, 3005.0, 3005.2, 1.0);
        assert_eq!(out, Some(0.0));
    }

    #[test]
    fn random_agent_deterministyczny_i_zmienia_pozycje() {
        let run = |seed: u64| {
            let mut a = RandomAgent::new(1.0, 1000, 0.5, seed);
            let mut got = Vec::new();
            let mut pos = 0.0;
            for i in 0..600 {
                if let Some(t) = a.on_tick(i * 1000, 3000.0, 3000.2, pos) {
                    pos = t;
                    got.push(t);
                }
            }
            got
        };
        assert_eq!(run(7), run(7), "ten sam seed = ta sama trajektoria");
        assert!(!run(7).is_empty(), "agent w ogóle handluje");
        assert_ne!(run(7), run(8), "różne seedy = różne trajektorie");
    }

    #[test]
    fn paper_book_round_trip_kosztuje_spread_plus_prowizje() {
        let mut b = PaperBook::new(0.035);
        b.trade_to(1.0, 3000.0, 3000.2);
        b.trade_to(0.0, 3000.0, 3000.2);
        // kupno po 3000.2, sprzedaż po 3000.0: -0.2 spread, -0.07 prowizje
        assert!((b.cash - (-0.27)).abs() < 1e-9, "cash={}", b.cash);
        assert_eq!(b.trades, 2);
        assert_eq!(b.position, 0.0);
        assert!((b.equity(3000.0, 3000.2) - (-0.27)).abs() < 1e-9);
    }

    #[test]
    fn paper_book_short_i_equity_likwidacyjne() {
        let mut b = PaperBook::new(0.0);
        b.trade_to(-2.0, 3000.0, 3000.4);
        // sprzedaż 2 po 3000.0 → cash 6000; odkup po ask
        assert!((b.equity(3000.0, 3000.4) - (-0.8)).abs() < 1e-9);
        b.trade_to(0.0, 2990.0, 2990.4);
        assert!((b.cash - 2.0 * (3000.0 - 2990.4)).abs() < 1e-9);
    }
}
