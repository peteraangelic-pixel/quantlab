//! Arena LLM: model z LM Studio DECYDUJE o pozycjach na koncie DEMO.
//!
//! To świadome, autoryzowane przez użytkownika (2026-07-18) odstępstwo od
//! zasady „LLM nie decyduje" — kontrolowany EKSPERYMENT z hipotezą ex ante
//! w research/experiments.jsonl: każdy model gra 25 min na koszyku krypto
//! przeciwko losowym kontrolom papierowym decydującym w tych samych rundach.
//! Warstwa wykonawcza dziedziczy pełny kontrakt bezpieczeństwa runnera
//! (audyt, kill-switch, limity, stany niepewne).

use anyhow::{bail, Context, Result};
use serde_json::Value;

use crate::agents::PaperBook;

/// Decyzja modelu w jednej rundzie.
#[derive(Debug, Clone, PartialEq)]
pub enum Decision {
    OpenLong(String),
    OpenShort(String),
    /// Zamknij pozycję o numerze slotu pokazanym w prompcie.
    Close(usize),
    CloseAll,
    Hold,
}

/// Maksimum akcji w jednej rundzie (paczka {"actions":[...]}).
pub const MAX_ACTIONS_PER_ROUND: usize = 5;

fn decision_from_value(v: &Value) -> Result<Decision> {
    let action = v["action"].as_str().context("brak pola action")?;
    let symbol = || {
        v["symbol"]
            .as_str()
            .map(|s| s.to_uppercase().replace('/', ""))
            .context("brak pola symbol przy open")
    };
    Ok(match action {
        "open_long" => Decision::OpenLong(symbol()?),
        "open_short" => Decision::OpenShort(symbol()?),
        "close" => Decision::Close(
            v["slot"]
                .as_u64()
                .context("close wymaga pola slot (liczba)")? as usize,
        ),
        "close_all" => Decision::CloseAll,
        "hold" => Decision::Hold,
        other => bail!("nieznana akcja: {other}"),
    })
}

/// Wyciąga decyzje z odpowiedzi modelu: tnie bloki myślenia i szuka
/// pierwszego obiektu JSON — pojedynczej akcji ALBO paczki
/// {"actions":[...]} (maks MAX_ACTIONS_PER_ROUND). Wszystko inne = błąd
/// (liczony jako runda nieważna, NIE jako hold).
pub fn parse_decisions(text: &str) -> Result<Vec<Decision>> {
    let mut t = text;
    // Modele "myślące" opakowują rozumowanie w <think>…</think>.
    if let Some(end) = t.rfind("</think>") {
        t = &t[end + "</think>".len()..];
    }
    let start = t.find('{').context("brak obiektu JSON w odpowiedzi")?;
    // Od pierwszej '{' szukamy zbalansowanego nawiasu.
    let bytes = &t.as_bytes()[start..];
    let mut depth = 0usize;
    let mut end = None;
    for (i, b) in bytes.iter().enumerate() {
        match b {
            b'{' => depth += 1,
            b'}' => {
                depth -= 1;
                if depth == 0 {
                    end = Some(start + i + 1);
                    break;
                }
            }
            _ => {}
        }
    }
    let end = end.context("niedomknięty JSON w odpowiedzi")?;
    let v: Value = serde_json::from_str(&t[start..end])
        .with_context(|| format!("niepoprawny JSON: {}", &t[start..end]))?;
    if let Some(arr) = v["actions"].as_array() {
        anyhow::ensure!(!arr.is_empty(), "pusta paczka actions");
        arr.iter()
            .take(MAX_ACTIONS_PER_ROUND)
            .map(decision_from_value)
            .collect()
    } else {
        Ok(vec![decision_from_value(&v)?])
    }
}

/// Symbol koszyka z wolumenem otwarcia dobranym do celu notional.
#[derive(Debug, Clone)]
pub struct ArenaSymbol {
    pub id: i64,
    pub name: String,
    /// Jednostki bazowe na jedno otwarcie (>= min_volume, krok 0.01).
    pub qty: f64,
    /// Przelicznik waluty kwotowania na USD (BTCEUR ≈ 1.08); PnL live
    /// i tak przychodzi w USD — to tylko dla ksiąg papierowych kontroli.
    pub quote_usd: f64,
}

/// Dobiera wolumen otwarcia: cel `notional_usd`, krok 0.01 jednostki,
/// minimum `min_volume_cents` (setne jednostki, z detali symbolu).
pub fn qty_for_notional(notional_usd: f64, mid: f64, quote_usd: f64, min_volume_cents: i64) -> f64 {
    let units = notional_usd / (mid * quote_usd);
    let cents = (units * 100.0).round() as i64;
    (cents.max(min_volume_cents).max(1)) as f64 / 100.0
}

/// Otwarta pozycja w prompcie (i w księgach kontroli).
#[derive(Debug, Clone)]
pub struct PromptPosition {
    pub slot: usize,
    pub symbol: String,
    pub side: &'static str,
    pub qty: f64,
    pub entry: f64,
    pub upnl_usd: f64,
}

/// Buduje parę (system, user) dla rundy decyzyjnej.
/// System: rola i format odpowiedzi. User: dane rynkowe i stan konta.
pub fn build_prompt(
    universe: &[ArenaSymbol],
    history: &std::collections::HashMap<i64, Vec<(i64, f64)>>,
    quotes: &std::collections::HashMap<i64, (f64, f64)>,
    positions: &[PromptPosition],
    realized_usd: f64,
    minutes_left: i64,
    free_slots: usize,
) -> (String, String) {
    let system = "Jesteś agentem tradingowym w eksperymencie badawczym na koncie DEMO. \
                  Grasz na koszyku kryptowalut. Twoim celem jest maksymalny zysk netto \
                  w USD do końca sesji. Możesz trzymać WIELE pozycji jednocześnie, na \
                  różnych symbolach i w różnych kierunkach — dywersyfikacja i \
                  piramidowanie są dozwolone. Odpowiadasz WYŁĄCZNIE jednym obiektem \
                  JSON, bez żadnego tekstu wokół. Pojedyncza akcja:\n\
                  {\"action\":\"open_long\",\"symbol\":\"BTCUSD\"}\n\
                  {\"action\":\"open_short\",\"symbol\":\"ETHUSD\"}\n\
                  {\"action\":\"close\",\"slot\":3}\n\
                  {\"action\":\"close_all\"}\n\
                  {\"action\":\"hold\"}\n\
                  albo paczka kilku akcji naraz (maks 5):\n\
                  {\"actions\":[{\"action\":\"open_long\",\"symbol\":\"BTCUSD\"},\
                  {\"action\":\"open_short\",\"symbol\":\"SOLUSD\"}]}"
        .to_string();

    let mut user = String::new();
    use std::fmt::Write as _;
    let _ = writeln!(
        user,
        "Pozostało minut sesji: {minutes_left}. Wolne sloty: {free_slots}."
    );
    let _ = writeln!(user, "Zrealizowany PnL netto: {realized_usd:+.2} USD.\n");
    let _ = writeln!(
        user,
        "Rynek (ostatnie notowania, ceny mid; spread = twój koszt wejścia+wyjścia):"
    );
    for s in universe {
        let (bid, ask) = quotes.get(&s.id).copied().unwrap_or((0.0, 0.0));
        if bid <= 0.0 {
            continue;
        }
        let mid = (bid + ask) / 2.0;
        let spread_bp = (ask - bid) / mid * 10_000.0;
        let hist = history.get(&s.id);
        let series: Vec<String> = hist
            .map(|h| {
                h.iter()
                    .map(|(ts_off, m)| format!("{}m:{m:.5}", ts_off / 60_000))
                    .collect()
            })
            .unwrap_or_default();
        let _ = writeln!(
            user,
            "{} mid={mid:.5} spread={spread_bp:.1}bp qty_otwarcia={} historia[{}]",
            s.name,
            s.qty,
            series.join(" ")
        );
    }
    let _ = writeln!(user, "\nTwoje otwarte pozycje:");
    if positions.is_empty() {
        let _ = writeln!(user, "(brak)");
    }
    for p in positions {
        let _ = writeln!(
            user,
            "slot {}: {} {} qty={} wejście={:.5} uPnL={:+.2} USD",
            p.slot, p.side, p.symbol, p.qty, p.entry, p.upnl_usd
        );
    }
    let _ = write!(user, "\nPodaj JEDNĄ akcję jako obiekt JSON.");
    (system, user)
}

// ------------------------- losowa kontrola rundowa ---------------------------

/// Kontrola: w każdej rundzie decyzyjnej LLM wybiera LOSOWĄ legalną akcję
/// z tej samej przestrzeni (open long/short na losowym symbolu, close
/// losowej pozycji, hold) i księguje ją papierowo po bid/ask.
pub struct RoundControl {
    pub name: String,
    state: u64,
    /// Księga per symbol (PnL w walucie kwotowania → suma po quote_usd).
    books: std::collections::HashMap<i64, PaperBook>,
    /// Otwarte papierowe pozycje: (symbol_id, znak, qty).
    pub open: Vec<(i64, f64, f64)>,
    pub rounds: u32,
}

impl RoundControl {
    pub fn new(name: &str, seed: u64) -> Self {
        Self {
            name: name.to_string(),
            state: seed.wrapping_mul(0x9E37_79B9_7F4A_7C15) | 1,
            books: Default::default(),
            open: Vec::new(),
            rounds: 0,
        }
    }

    fn next_u64(&mut self) -> u64 {
        // xorshift64* — deterministyczny, jak RandomAgent.
        let mut x = self.state;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.state = x;
        x.wrapping_mul(0x2545_F491_4F6C_DD1D)
    }

    /// Lustrzana runda: wykonuje `k` LOSOWYCH legalnych akcji — tyle samo,
    /// ile model faktycznie zakolejkował w tej rundzie (ten sam budżet
    /// obrotu; hold modelu = k 0 = kontrola też nic nie robi).
    pub fn act_n(
        &mut self,
        universe: &[ArenaSymbol],
        quotes: &std::collections::HashMap<i64, (f64, f64)>,
        max_pos: usize,
        k: usize,
    ) {
        self.rounds += 1;
        for _ in 0..k {
            self.act_once(universe, quotes, max_pos);
        }
    }

    fn act_once(
        &mut self,
        universe: &[ArenaSymbol],
        quotes: &std::collections::HashMap<i64, (f64, f64)>,
        max_pos: usize,
    ) {
        let can_open = self.open.len() < max_pos;
        let can_close = !self.open.is_empty();
        // Przestrzeń akcji obrotowych jak u LLM: open_long / open_short / close.
        let mut actions: Vec<u8> = Vec::new();
        if can_open {
            actions.push(1);
            actions.push(2);
        }
        if can_close {
            actions.push(3);
        }
        if actions.is_empty() {
            return;
        }
        let a = actions[(self.next_u64() % actions.len() as u64) as usize];
        match a {
            1 | 2 => {
                let s = &universe[(self.next_u64() % universe.len() as u64) as usize];
                let Some(&(bid, ask)) = quotes.get(&s.id) else {
                    return;
                };
                if bid <= 0.0 {
                    return;
                }
                let sign = if a == 1 { 1.0 } else { -1.0 };
                let book = self
                    .books
                    .entry(s.id)
                    .or_insert_with(|| PaperBook::new(0.0));
                book.trade_to(book.position + sign * s.qty, bid, ask);
                self.open.push((s.id, sign, s.qty));
            }
            3 => {
                let i = (self.next_u64() % self.open.len() as u64) as usize;
                let (sym_id, sign, qty) = self.open.swap_remove(i);
                let Some(&(bid, ask)) = quotes.get(&sym_id) else {
                    return;
                };
                if bid <= 0.0 {
                    return;
                }
                let book = self
                    .books
                    .entry(sym_id)
                    .or_insert_with(|| PaperBook::new(0.0));
                book.trade_to(book.position - sign * qty, bid, ask);
            }
            _ => {}
        }
    }

    /// Equity w USD (księgi w walucie kwotowania × quote_usd).
    pub fn equity_usd(
        &self,
        universe: &[ArenaSymbol],
        quotes: &std::collections::HashMap<i64, (f64, f64)>,
    ) -> f64 {
        let mut sum = 0.0;
        for s in universe {
            if let Some(book) = self.books.get(&s.id) {
                let (bid, ask) = quotes.get(&s.id).copied().unwrap_or((0.0, 0.0));
                if bid > 0.0 {
                    sum += book.equity(bid, ask) * s.quote_usd;
                }
            }
        }
        sum
    }

    pub fn trades(&self) -> u32 {
        self.books.values().map(|b| b.trades).sum()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_czysty_json_i_warianty() {
        assert_eq!(
            parse_decisions(r#"{"action":"open_long","symbol":"btcusd"}"#).unwrap(),
            vec![Decision::OpenLong("BTCUSD".into())]
        );
        assert_eq!(
            parse_decisions("```json\n{\"action\":\"close\",\"slot\":3}\n```").unwrap(),
            vec![Decision::Close(3)]
        );
        assert_eq!(
            parse_decisions(r#"{"action":"hold"}"#).unwrap(),
            vec![Decision::Hold]
        );
        assert_eq!(
            parse_decisions(r#"{"action":"close_all"}"#).unwrap(),
            vec![Decision::CloseAll]
        );
    }

    #[test]
    fn parse_paczka_akcji_z_limitem() {
        let t = r#"{"actions":[
            {"action":"open_long","symbol":"BTCUSD"},
            {"action":"open_short","symbol":"SOLUSD"},
            {"action":"close","slot":1}]}"#;
        assert_eq!(
            parse_decisions(t).unwrap(),
            vec![
                Decision::OpenLong("BTCUSD".into()),
                Decision::OpenShort("SOLUSD".into()),
                Decision::Close(1),
            ]
        );
        // Ponad MAX_ACTIONS_PER_ROUND jest przycinane.
        let many = format!(
            r#"{{"actions":[{}]}}"#,
            std::iter::repeat_n(r#"{"action":"open_long","symbol":"BTCUSD"}"#, 9)
                .collect::<Vec<_>>()
                .join(",")
        );
        assert_eq!(parse_decisions(&many).unwrap().len(), MAX_ACTIONS_PER_ROUND);
        // Jedna zła akcja w paczce psuje całą rundę (bez cichych połówek).
        assert!(parse_decisions(r#"{"actions":[{"action":"open_long"}]}"#).is_err());
    }

    #[test]
    fn parse_tnie_blok_myslenia() {
        let t = "<think>{\"action\":\"open_long\"} rozważam…</think>\n\
                 {\"action\":\"open_short\",\"symbol\":\"ETH/USD\"}";
        assert_eq!(
            parse_decisions(t).unwrap(),
            vec![Decision::OpenShort("ETHUSD".into())]
        );
    }

    #[test]
    fn parse_smieci_to_blad_nie_hold() {
        assert!(parse_decisions("kupuję bitcoina!").is_err());
        assert!(parse_decisions(r#"{"action":"buy"}"#).is_err());
        assert!(
            parse_decisions(r#"{"action":"open_long"}"#).is_err(),
            "open bez symbolu"
        );
        assert!(
            parse_decisions(r#"{"action":"close"}"#).is_err(),
            "close bez slotu"
        );
    }

    #[test]
    fn qty_szanuje_minimum_i_krok() {
        // $1000 przy BTC 64k → 0.02 BTC (krok 0.01, min 0.01).
        assert_eq!(qty_for_notional(1000.0, 64_000.0, 1.0, 1), 0.02);
        // $1000 przy SUI 0.73, min_volume 1000 (10 jednostek) → duży wolumen.
        assert!(qty_for_notional(1000.0, 0.7355, 1.0, 1000) >= 10.0);
        // Nigdy zero.
        assert_eq!(qty_for_notional(0.01, 64_000.0, 1.0, 1), 0.01);
    }

    #[test]
    fn kontrola_szanuje_limity_i_jest_deterministyczna() {
        let uni = vec![ArenaSymbol {
            id: 1,
            name: "BTCUSD".into(),
            qty: 0.02,
            quote_usd: 1.0,
        }];
        let mut quotes = std::collections::HashMap::new();
        quotes.insert(1i64, (64_000.0, 64_010.0));
        let mut c1 = RoundControl::new("c", 7);
        let mut c2 = RoundControl::new("c", 7);
        for _ in 0..200 {
            c1.act_n(&uni, &quotes, 3, 1);
            c2.act_n(&uni, &quotes, 3, 1);
        }
        assert!(c1.open.len() <= 3, "limit pozycji przestrzegany");
        assert_eq!(
            c1.open.len(),
            c2.open.len(),
            "ten sam seed = ta sama trajektoria"
        );
        assert!((c1.equity_usd(&uni, &quotes) - c2.equity_usd(&uni, &quotes)).abs() < 1e-9);
        // Losowy handel na spreadzie musi kosztować (equity <= 0 po wielu rundach).
        assert!(c1.equity_usd(&uni, &quotes) <= 0.0);
    }

    #[test]
    fn prompt_zawiera_rynek_i_pozycje() {
        let uni = vec![ArenaSymbol {
            id: 1,
            name: "BTCUSD".into(),
            qty: 0.02,
            quote_usd: 1.0,
        }];
        let mut quotes = std::collections::HashMap::new();
        quotes.insert(1i64, (64_000.0, 64_010.0));
        let mut hist = std::collections::HashMap::new();
        hist.insert(1i64, vec![(-120_000i64, 63_990.0), (0, 64_005.0)]);
        let pos = vec![PromptPosition {
            slot: 2,
            symbol: "BTCUSD".into(),
            side: "LONG",
            qty: 0.02,
            entry: 63_950.0,
            upnl_usd: 1.1,
        }];
        let (sys, user) = build_prompt(&uni, &hist, &quotes, &pos, -3.5, 17, 18);
        assert!(sys.contains("open_long"));
        assert!(user.contains("BTCUSD"));
        assert!(user.contains("slot 2"));
        assert!(user.contains("Pozostało minut sesji: 17"));
    }
}
