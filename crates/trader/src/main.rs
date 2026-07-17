//! trader — zlecenia na koncie DEMO przez sesję FIX TRADE (Etap 5, przedsionek).
//!
//! CLI do ręcznego i skryptowego składania zleceń market na demo. Celowo
//! minimalny: market-only, twarde sufity wolumenu per symbol, odmowa pracy
//! na hoście innym niż demo. Sesja TRADE żyje tylko na czas komendy —
//! to nie jest długożyjący bot (ten przyjdzie z areną na żywym feedzie).
//!
//! Mapa symbol→ID pochodzi ze zrzutu recordera (data/ticks/fix_symbols.tsv)
//! — celowo NIE otwieramy drugiej sesji QUOTE (wykopałaby recordera).
//!
//! Zamknięcie pozycji = zlecenie przeciwne z PosMaintRptID (721) — patrz
//! help.ctrader.com/fix/specification.
//!
//! Użycie:
//!   trader <config.toml> positions
//!   trader <config.toml> open <SYMBOL> <buy|sell> <qty> [--close <pos_id>]
//!   trader <config.toml> close <pos_id>
//!   trader <config.toml> smoke     # pełny cykl: pozycje → mikro-otwarcie
//!                                  # XAUUSD → weryfikacja → zamknięcie

use std::collections::HashMap;
use std::time::Duration;

use anyhow::{bail, ensure, Context, Result};
use fix::{connect, FixConfig, FixReceiver, FixSender, RawMsg};
use serde::Deserialize;
use tokio::time::timeout;
use tracing::{info, warn};

/// Ile czekamy na pojedynczą wiadomość, zanim uznamy sesję za martwą.
const WAIT: Duration = Duration::from_secs(20);

// ------------------------------- konfiguracja -------------------------------

#[derive(Debug, Deserialize)]
struct Cfg {
    fix: FixSection,
}

#[derive(Debug, Deserialize)]
struct FixSection {
    host: String,
    /// Port sesji TRADE (SSL). QUOTE (5211) zostaje dla recordera.
    #[serde(default = "default_trade_port")]
    trade_port: u16,
    sender_comp_id: String,
    #[serde(default = "default_target_comp")]
    target_comp_id: String,
    username: String,
    password: String,
}

fn default_trade_port() -> u16 {
    5212 // TRADE SSL
}
fn default_target_comp() -> String {
    "cServer".into()
}

// ------------------------------ bezpieczniki --------------------------------

/// Twarde sufity wolumenu (tag 38) per symbol, w jednostkach brokera.
/// Interpretację jednostek weryfikuje `smoke` (wolumen pozycji w raporcie AP
/// musi się zgadzać z wysłanym 38) — do tego czasu sufity są konserwatywne.
/// Symbol spoza listy = odmowa (żadnych cichych domysłów).
fn max_qty(symbol: &str) -> Option<f64> {
    Some(match symbol {
        "XAUUSD" => 5.0,                  // ≤ 5 oz  (0.05 lota po 100 oz)
        "EURUSD" | "USDJPY" => 10_000.0,  // ≤ 0.1 lota
        "US500" | "NAS100" => 5.0,        // ≤ 5 indeksów
        "BTCUSD" => 0.05,                 // ≤ 0.05 BTC
        "XTIUSD" => 10.0,                 // ≤ 10 baryłek
        _ => return None,
    })
}

/// Strona zamykająca pozycję: przeciwna do strony otwarcia.
fn close_side(long_qty: f64) -> &'static str {
    if long_qty > 0.0 {
        "2" // pozycja długa → sprzedaj
    } else {
        "1" // pozycja krótka → kup
    }
}

// ------------------------------ mapa symboli --------------------------------

struct SymbolMap {
    by_name: HashMap<String, i64>,
    by_id: HashMap<i64, String>,
}

impl SymbolMap {
    fn parse(tsv: &str) -> Self {
        let mut by_name = HashMap::new();
        let mut by_id = HashMap::new();
        for line in tsv.lines() {
            let mut it = line.splitn(2, '\t');
            if let (Some(id), Some(name)) = (it.next(), it.next()) {
                if let Ok(id) = id.trim().parse::<i64>() {
                    by_name.insert(name.trim().to_string(), id);
                    by_id.insert(id, name.trim().to_string());
                }
            }
        }
        Self { by_name, by_id }
    }

    fn load(path: &str) -> Result<Self> {
        let txt = std::fs::read_to_string(path)
            .with_context(|| format!("brak mapy symboli: {path} (zrzuca ją recorder)"))?;
        let map = Self::parse(&txt);
        ensure!(!map.by_name.is_empty(), "pusta mapa symboli: {path}");
        Ok(map)
    }

    fn id(&self, name: &str) -> Result<i64> {
        self.by_name
            .get(name)
            .copied()
            .with_context(|| format!("nieznany symbol: {name}"))
    }

    fn name(&self, id: i64) -> String {
        self.by_id
            .get(&id)
            .cloned()
            .unwrap_or_else(|| format!("#{id}"))
    }
}

// ------------------------------- treść zleceń -------------------------------

fn transact_time() -> String {
    chrono::Utc::now().format("%Y%m%d-%H:%M:%S%.3f").to_string()
}

/// Treść NewOrderSingle (35=D), market. `close_pos` = zamknięcie tej pozycji.
fn order_body(
    cl_ord_id: &str,
    symbol_id: i64,
    side: &str,
    qty: f64,
    close_pos: Option<&str>,
) -> Vec<(u32, String)> {
    let mut body = vec![
        (11, cl_ord_id.to_string()),
        (55, symbol_id.to_string()),
        (54, side.to_string()),
        (60, transact_time()),
        (38, format!("{qty}")),
        (40, "1".to_string()), // market
    ];
    if let Some(pos) = close_pos {
        body.push((721, pos.to_string()));
    }
    body
}

// -------------------------------- sesja TRADE -------------------------------

async fn connect_trade(fx: &FixSection) -> Result<(FixSender, FixReceiver)> {
    ensure!(
        fx.host.contains("demo"),
        "ODMOWA: trader działa wyłącznie na hoście demo (host={})",
        fx.host
    );
    let cfg = FixConfig {
        host: fx.host.clone(),
        port: fx.trade_port,
        sender_comp_id: fx.sender_comp_id.clone(),
        target_comp_id: fx.target_comp_id.clone(),
        sub_id: "TRADE".into(),
        username: fx.username.clone(),
        password: fx.password.clone(),
        heartbeat_secs: 30,
    };
    let (tx, mut rx) = connect(&cfg).await?;
    tx.logon(&cfg).await?;
    loop {
        let msg = next_msg(&tx, &mut rx).await.context("czekanie na logon TRADE")?;
        match msg.msg_type() {
            "A" => {
                info!("TRADE: zalogowano ({}:{})", fx.host, fx.trade_port);
                return Ok((tx, rx));
            }
            "5" => bail!("TRADE: logout przy logonie: {}", msg.get(58).unwrap_or("-")),
            "3" | "j" => bail!("TRADE: reject przy logonie: {}", msg.get(58).unwrap_or("-")),
            other => warn!("TRADE: ignoruję {other} przed logonem"),
        }
    }
}

/// Następna wiadomość merytoryczna; heartbeaty przezroczyste, TestRequest
/// dostaje odpowiedź (inaczej serwer nas rozłączy po 3× heartbeat).
async fn next_msg(tx: &FixSender, rx: &mut FixReceiver) -> Result<RawMsg> {
    loop {
        let msg = timeout(WAIT, rx.next())
            .await
            .context("timeout: brak wiadomości FIX w 20 s")??;
        match msg.msg_type() {
            "0" => continue,
            "1" => {
                tx.heartbeat(msg.get(112)).await?;
                continue;
            }
            _ => return Ok(msg),
        }
    }
}

// -------------------------------- pozycje -----------------------------------

#[derive(Debug, Clone)]
struct Position {
    id: String,
    symbol_id: i64,
    long: f64,
    short: f64,
    entry: String,
}

impl Position {
    fn qty(&self) -> f64 {
        if self.long > 0.0 {
            self.long
        } else {
            self.short
        }
    }
}

async fn fetch_positions(tx: &FixSender, rx: &mut FixReceiver) -> Result<Vec<Position>> {
    let req_id = format!("pos-{}", chrono::Utc::now().timestamp_millis());
    tx.send("AN", vec![(710, req_id.clone())]).await?;
    let mut out = Vec::new();
    let mut total: Option<usize> = None;
    loop {
        let msg = next_msg(tx, rx).await.context("czekanie na PositionReport")?;
        if msg.msg_type() != "AP" {
            warn!("pozycje: ignoruję {} ({:?})", msg.msg_type(), msg.get(58));
            continue;
        }
        if msg.get(710) != Some(req_id.as_str()) {
            continue;
        }
        if msg.get(728) == Some("2") {
            return Ok(out); // brak pozycji
        }
        if let Some(t) = msg.get(727).and_then(|v| v.parse::<usize>().ok()) {
            total = Some(t);
            if t == 0 {
                return Ok(out);
            }
        }
        if let (Some(id), Some(sym)) = (msg.get(721), msg.get(55)) {
            out.push(Position {
                id: id.to_string(),
                symbol_id: sym.parse().unwrap_or(-1),
                long: msg.get(704).and_then(|v| v.parse().ok()).unwrap_or(0.0),
                short: msg.get(705).and_then(|v| v.parse().ok()).unwrap_or(0.0),
                entry: msg.get(730).unwrap_or("-").to_string(),
            });
        }
        if let Some(t) = total {
            if out.len() >= t {
                return Ok(out);
            }
        }
    }
}

fn print_positions(positions: &[Position], sym: &SymbolMap) {
    if positions.is_empty() {
        println!("brak otwartych pozycji");
        return;
    }
    println!("pozycje ({}):", positions.len());
    for p in positions {
        let (side, qty) = if p.long > 0.0 {
            ("LONG", p.long)
        } else {
            ("SHORT", p.short)
        };
        println!(
            "  id={} {} {} qty={} wejście={}",
            p.id,
            sym.name(p.symbol_id),
            side,
            qty,
            p.entry
        );
    }
}

// -------------------------------- zlecenia ----------------------------------

/// Wysyła market i czeka na terminalny ExecutionReport. Zwraca (OrdStatus,
/// pos_id z 721 jeśli był).
async fn send_market(
    tx: &FixSender,
    rx: &mut FixReceiver,
    symbol_id: i64,
    side: &str,
    qty: f64,
    close_pos: Option<&str>,
) -> Result<(String, Option<String>)> {
    let cl_ord_id = format!("ql-{}", chrono::Utc::now().timestamp_millis());
    tx.send("D", order_body(&cl_ord_id, symbol_id, side, qty, close_pos))
        .await?;
    let mut pos_id: Option<String> = None;
    loop {
        let msg = next_msg(tx, rx).await.context("czekanie na ExecutionReport")?;
        match msg.msg_type() {
            "8" => {
                if msg.get(11) != Some(cl_ord_id.as_str()) {
                    continue; // raport innego zlecenia (np. z historii sesji)
                }
                let status = msg.get(39).unwrap_or("?").to_string();
                if let Some(p) = msg.get(721) {
                    pos_id = Some(p.to_string());
                }
                println!(
                    "  exec: OrdStatus={} ExecType={} CumQty={} AvgPx={} pos={} text={}",
                    status,
                    msg.get(150).unwrap_or("-"),
                    msg.get(14).unwrap_or("-"),
                    msg.get(6).unwrap_or("-"),
                    msg.get(721).unwrap_or("-"),
                    msg.get(58).unwrap_or("-"),
                );
                match status.as_str() {
                    "2" | "8" | "4" | "C" => return Ok((status, pos_id)),
                    _ => continue,
                }
            }
            "3" | "j" => bail!("reject zlecenia: {}", msg.get(58).unwrap_or("-")),
            other => warn!("zlecenie: ignoruję {other}"),
        }
    }
}

fn check_qty(symbol: &str, qty: f64) -> Result<()> {
    ensure!(qty > 0.0, "qty musi być dodatnie");
    let cap = max_qty(symbol)
        .with_context(|| format!("symbol {symbol} poza listą dozwolonych — odmowa"))?;
    ensure!(
        qty <= cap,
        "qty {qty} > twardy sufit {cap} dla {symbol} — odmowa"
    );
    Ok(())
}

// ---------------------------------- main ------------------------------------

fn usage() -> ! {
    eprintln!(
        "użycie: trader <config.toml> <positions|open|close|smoke> [args]\n\
         \n  positions\n  open <SYMBOL> <buy|sell> <qty> [--close <pos_id>]\n  \
         close <pos_id>\n  smoke\n\
         \nmapa symboli: --symbols <plik.tsv> (domyślnie data/ticks/fix_symbols.tsv)"
    );
    std::process::exit(2);
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "info".into()),
        )
        .init();

    let mut args: Vec<String> = std::env::args().skip(1).collect();
    let mut symbols_path = "data/ticks/fix_symbols.tsv".to_string();
    if let Some(i) = args.iter().position(|a| a == "--symbols") {
        ensure!(i + 1 < args.len(), "--symbols wymaga ścieżki");
        symbols_path = args.remove(i + 1);
        args.remove(i);
    }
    if args.len() < 2 {
        usage();
    }
    let cfg: Cfg = toml::from_str(
        &std::fs::read_to_string(&args[0])
            .with_context(|| format!("brak configu: {}", args[0]))?,
    )
    .context("parsowanie configu")?;
    let sym = SymbolMap::load(&symbols_path)?;

    match args[1].as_str() {
        "positions" => {
            let (tx, mut rx) = connect_trade(&cfg.fix).await?;
            let positions = fetch_positions(&tx, &mut rx).await?;
            print_positions(&positions, &sym);
        }
        "open" => {
            if args.len() < 5 {
                usage();
            }
            let symbol = args[2].to_uppercase();
            let side = match args[3].to_lowercase().as_str() {
                "buy" => "1",
                "sell" => "2",
                _ => usage(),
            };
            let qty: f64 = args[4].parse().context("qty nie jest liczbą")?;
            check_qty(&symbol, qty)?;
            let close_pos = args
                .iter()
                .position(|a| a == "--close")
                .and_then(|i| args.get(i + 1))
                .cloned();
            let (tx, mut rx) = connect_trade(&cfg.fix).await?;
            let (status, pos) = send_market(
                &tx,
                &mut rx,
                sym.id(&symbol)?,
                side,
                qty,
                close_pos.as_deref(),
            )
            .await?;
            println!("wynik: OrdStatus={status} pos_id={}", pos.as_deref().unwrap_or("-"));
        }
        "close" => {
            if args.len() < 3 {
                usage();
            }
            let pos_id = args[2].clone();
            let (tx, mut rx) = connect_trade(&cfg.fix).await?;
            let positions = fetch_positions(&tx, &mut rx).await?;
            let p = positions
                .iter()
                .find(|p| p.id == pos_id)
                .with_context(|| format!("pozycja {pos_id} nie istnieje"))?
                .clone();
            let (status, _) = send_market(
                &tx,
                &mut rx,
                p.symbol_id,
                close_side(p.long),
                p.qty(),
                Some(&p.id),
            )
            .await?;
            println!("zamknięcie: OrdStatus={status}");
        }
        "smoke" => {
            // Pełny cykl na mikro-wolumenie XAUUSD. Weryfikuje też
            // INTERPRETACJĘ JEDNOSTEK: wolumen w raporcie pozycji musi być
            // równy wysłanemu 38 (1 = 1 oz = 0.01 lota).
            let (tx, mut rx) = connect_trade(&cfg.fix).await?;
            println!("== 1. pozycje przed ==");
            let before = fetch_positions(&tx, &mut rx).await?;
            print_positions(&before, &sym);

            println!("== 2. otwieram XAUUSD BUY qty=1 (mikro) ==");
            let (status, pos) =
                send_market(&tx, &mut rx, sym.id("XAUUSD")?, "1", 1.0, None).await?;
            ensure!(status == "2", "otwarcie nie wypełnione (OrdStatus={status})");

            println!("== 3. pozycje po otwarciu ==");
            let after = fetch_positions(&tx, &mut rx).await?;
            print_positions(&after, &sym);
            let new_pos = match &pos {
                Some(id) => after.iter().find(|p| &p.id == id).cloned(),
                None => after
                    .iter()
                    .find(|p| !before.iter().any(|b| b.id == p.id))
                    .cloned(),
            }
            .context("nie znalazłem świeżej pozycji w raporcie AP")?;
            let vol = new_pos.qty();
            println!(
                "  świeża pozycja id={} qty={} (wysłane 38=1 → jednostki {})",
                new_pos.id,
                vol,
                if (vol - 1.0).abs() < 1e-9 {
                    "POTWIERDZONE: 1 = 1 oz = 0.01 lota"
                } else {
                    "UWAGA: INNE NIŻ ZAKŁADANE — sprawdź sufity!"
                }
            );

            println!("== 4. zamykam pozycję {} ==", new_pos.id);
            let (status, _) = send_market(
                &tx,
                &mut rx,
                new_pos.symbol_id,
                close_side(new_pos.long),
                vol,
                Some(&new_pos.id),
            )
            .await?;
            ensure!(status == "2", "zamknięcie nie wypełnione (OrdStatus={status})");

            println!("== 5. pozycje po zamknięciu ==");
            let end = fetch_positions(&tx, &mut rx).await?;
            print_positions(&end, &sym);
            ensure!(
                !end.iter().any(|p| p.id == new_pos.id),
                "pozycja {} nadal otwarta!",
                new_pos.id
            );
            println!("SMOKE OK: cykl otwórz→zweryfikuj→zamknij przeszedł.");
        }
        _ => usage(),
    }
    Ok(())
}

// ---------------------------------- testy -----------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sufity_wolumenu_znane_symbole_i_odmowa_nieznanych() {
        assert!(check_qty("XAUUSD", 1.0).is_ok());
        assert!(check_qty("XAUUSD", 5.0).is_ok());
        assert!(check_qty("XAUUSD", 5.01).is_err());
        assert!(check_qty("XAUUSD", 0.0).is_err());
        assert!(check_qty("XAUUSD", -1.0).is_err());
        assert!(check_qty("EURUSD", 10_000.0).is_ok());
        assert!(check_qty("EURUSD", 10_001.0).is_err());
        assert!(check_qty("GBPJPY", 0.01).is_err(), "symbol spoza listy = odmowa");
    }

    #[test]
    fn strona_zamykajaca_jest_przeciwna() {
        assert_eq!(close_side(1.0), "2", "long zamykamy sprzedażą");
        assert_eq!(close_side(0.0), "1", "short (long=0) zamykamy kupnem");
    }

    #[test]
    fn tresc_zlecenia_ma_wymagane_tagi_i_721_przy_zamknieciu() {
        let body = order_body("ql-1", 41, "1", 1.0, None);
        let get = |t: u32| body.iter().find(|(x, _)| *x == t).map(|(_, v)| v.as_str());
        assert_eq!(get(11), Some("ql-1"));
        assert_eq!(get(55), Some("41"));
        assert_eq!(get(54), Some("1"));
        assert_eq!(get(38), Some("1"));
        assert_eq!(get(40), Some("1"), "market");
        assert!(get(60).is_some(), "TransactTime wymagany");
        assert!(get(721).is_none());

        let body = order_body("ql-2", 41, "2", 1.0, Some("12345"));
        let get = |t: u32| body.iter().find(|(x, _)| *x == t).map(|(_, v)| v.as_str());
        assert_eq!(get(721), Some("12345"), "zamknięcie wskazuje pozycję");
    }

    #[test]
    fn mapa_symboli_parsuje_tsv_w_obie_strony() {
        let map = SymbolMap::parse("1\tEURUSD\n41\tXAUUSD\n99\tXTIUSD\n");
        assert_eq!(map.by_name.get("XAUUSD"), Some(&41));
        assert_eq!(map.name(1), "EURUSD");
        assert_eq!(map.name(777), "#777", "nieznane ID czytelnie oznaczone");
    }
}
