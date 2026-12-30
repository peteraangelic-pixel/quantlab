//! trader — zlecenia na koncie DEMO przez sesję FIX TRADE (Etap 5, przedsionek).
//!
//! Rola wg DECISIONS.md: FIX TRADE to HARNESS integracyjny demo (protokół,
//! stany, rekonsyliacja); kanoniczne wykonanie docelowo przez Open API.
//!
//! Kontrakt bezpieczeństwa (przegląd 2026-07-17, arena/codex.txt):
//! - ALLOWLISTA host+konto (nie tylko substring "demo"),
//! - AUDYT: każda intencja/exec/wynik dopisywane do JSONL PRZED skutkiem,
//! - IDEMPOTENCJA: timeout po wysłaniu 35=D = stan NIEPEWNY → zakaz
//!   ponawiania; `reconcile` wyjaśnia los zlecenia przez OrderStatusRequest
//!   (35=H), dopiero potem wolno działać dalej,
//! - LIMITY GLOBALNE: max pozycji otwartych, max zleceń dziennie, sufity
//!   wolumenu per symbol (symbol spoza listy = odmowa),
//! - KILL-SWITCH: istnienie pliku ops/KILL_SWITCH blokuje otwarcia
//!   (zamknięcia i odczyt zawsze dozwolone),
//! - przy JAKIMKOLWIEK niepewnym stanie w audycie otwarcia są zablokowane.
//!
//! LLM nigdy nie generuje buy/sell/wait dla tej bramki — decyzje podejmuje
//! wyłącznie deterministyczny kod (patrz DECISIONS.md).
//!
//! Użycie:
//!   trader <config.toml> positions
//!   trader <config.toml> open <SYMBOL> <buy|sell> <qty> [--close <pos_id>]
//!   trader <config.toml> close <pos_id>
//!   trader <config.toml> reconcile
//!   trader <config.toml> smoke

use std::collections::HashMap;
use std::io::Write as _;
use std::path::PathBuf;
use std::time::Duration;

use anyhow::{bail, ensure, Context, Result};
use fix::{connect, FixConfig, FixReceiver, FixSender, RawMsg};
use serde::Deserialize;
use serde_json::{json, Value};
use tokio::time::timeout;
use tracing::{info, warn};

/// Ile czekamy na pojedynczą wiadomość, zanim uznamy sesję za martwą.
const WAIT: Duration = Duration::from_secs(20);
/// Pary (host, login) z prawem handlu. Rozszerzenie = świadoma zmiana kodu.
const ALLOWED_DEMO: &[(&str, &str)] = &[("demo-uk-eqx-01.p.c-trader.com", "4249985")];

// ------------------------------- konfiguracja -------------------------------

#[derive(Debug, Deserialize)]
struct Cfg {
    fix: FixSection,
    #[serde(default)]
    trader: TraderSection,
}

/// Limity globalne — konfigurowalne, domyślnie SZEROKIE (decyzja usera
/// 2026-07-17: demo to poligon, limity mają łapać bugi typu „pętla
/// wysyła zlecenia bez końca", nie ograniczać eksperymenty).
#[derive(Debug, Deserialize)]
struct TraderSection {
    #[serde(default = "default_max_open_positions")]
    max_open_positions: usize,
    #[serde(default = "default_max_daily_orders")]
    max_daily_orders: usize,
}

impl Default for TraderSection {
    fn default() -> Self {
        Self {
            max_open_positions: default_max_open_positions(),
            max_daily_orders: default_max_daily_orders(),
        }
    }
}

fn default_max_open_positions() -> usize {
    50
}
fn default_max_daily_orders() -> usize {
    500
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

fn check_allowlist(host: &str, username: &str) -> Result<()> {
    ensure!(
        ALLOWED_DEMO
            .iter()
            .any(|(h, u)| *h == host && *u == username),
        "ODMOWA: para host={host} konto={username} poza allowlistą demo \
         (rozszerzenie wymaga zmiany w kodzie, celowo)"
    );
    Ok(())
}

fn kill_switch_path() -> PathBuf {
    std::env::var("QL_KILL_SWITCH")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from("ops/KILL_SWITCH"))
}

fn ensure_no_kill_switch() -> Result<()> {
    let p = kill_switch_path();
    ensure!(
        !p.exists(),
        "KILL-SWITCH aktywny ({}) — otwarcia zablokowane (zamknięcia dozwolone)",
        p.display()
    );
    Ok(())
}

/// Sufity wolumenu POJEDYNCZEGO zlecenia (tag 38), jednostki bazowe
/// brokera (ZWERYFIKOWANE smoke'em: 38=1 na XAUUSD = 1 oz = 0.01 lota,
/// pozycja 52626299). Szerokie — chronią przed pomyloną interpretacją
/// jednostek (np. wysłaniem lotów zamiast uncji), nie przed graniem.
/// Symbol spoza listy = odmowa (nie znamy jego jednostek).
fn max_qty(symbol: &str) -> Option<f64> {
    Some(match symbol {
        "XAUUSD" => 20.0,                 // ≤ 20 oz (0.2 lota)
        "EURUSD" | "USDJPY" => 100_000.0, // ≤ 1 lot
        "US500" | "NAS100" => 20.0,       // ≤ 20 indeksów
        "BTCUSD" => 0.5,                  // ≤ 0.5 BTC
        "XTIUSD" => 100.0,                // ≤ 100 baryłek
        _ => return None,
    })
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

/// Strona zamykająca pozycję: przeciwna do strony otwarcia.
fn close_side(long_qty: f64) -> &'static str {
    if long_qty > 0.0 {
        "2"
    } else {
        "1"
    }
}

// --------------------------------- audyt ------------------------------------

/// Dziennik JSONL: intencja PRZED wysłaniem, każdy ExecutionReport, wynik.
/// To jedyne źródło prawdy przy rekonsyliacji — bez wpisu nie ma zlecenia.
struct Audit {
    path: PathBuf,
}

impl Audit {
    fn open(path: &str) -> Result<Self> {
        let path = PathBuf::from(path);
        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir).context("tworzenie katalogu audytu")?;
        }
        Ok(Self { path })
    }

    fn append(&self, mut v: Value) -> Result<()> {
        v["ts_ms"] = json!(chrono::Utc::now().timestamp_millis());
        let mut f = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.path)
            .context("otwarcie dziennika audytu")?;
        writeln!(f, "{v}").context("zapis do dziennika audytu")?;
        f.sync_all().ok(); // audyt ma przeżyć pad procesu
        Ok(())
    }

    fn read(&self) -> String {
        std::fs::read_to_string(&self.path).unwrap_or_default()
    }
}

#[derive(Debug, Clone, PartialEq)]
struct Intent {
    cl_ord_id: String,
    symbol_id: i64,
    side: String,
}

/// Statusy terminalne wg FIX: Filled/Rejected/Cancelled/Expired.
fn is_terminal(status: &str) -> bool {
    matches!(status, "2" | "8" | "4" | "C")
}

/// Intencje bez terminalnego wyniku w dzienniku = stan niepewny.
fn unresolved_intents(audit_text: &str) -> Vec<Intent> {
    let mut intents: Vec<Intent> = Vec::new();
    let mut resolved: Vec<String> = Vec::new();
    for line in audit_text.lines() {
        let Ok(v) = serde_json::from_str::<Value>(line) else {
            continue;
        };
        let cl = v["cl_ord_id"].as_str().unwrap_or_default().to_string();
        match v["event"].as_str() {
            Some("intent") => intents.push(Intent {
                cl_ord_id: cl,
                symbol_id: v["symbol_id"].as_i64().unwrap_or(-1),
                side: v["side"].as_str().unwrap_or("1").to_string(),
            }),
            Some("outcome") if is_terminal(v["status"].as_str().unwrap_or("")) => {
                resolved.push(cl);
            }
            _ => {}
        }
    }
    intents
        .into_iter()
        .filter(|i| !resolved.contains(&i.cl_ord_id))
        .collect()
}

/// Liczba intencji z danego dnia UTC ("YYYY-MM-DD") — limit dzienny.
fn intents_on_day(audit_text: &str, day: &str) -> usize {
    audit_text
        .lines()
        .filter_map(|l| serde_json::from_str::<Value>(l).ok())
        .filter(|v| v["event"] == "intent")
        .filter(|v| {
            v["ts_ms"]
                .as_i64()
                .and_then(chrono::DateTime::from_timestamp_millis)
                .map(|dt| dt.format("%Y-%m-%d").to_string() == day)
                .unwrap_or(false)
        })
        .count()
}

fn today_utc() -> String {
    chrono::Utc::now().format("%Y-%m-%d").to_string()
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

/// OrderStatusRequest (35=H) — rekonsyliacja losu zlecenia po timeoucie.
/// cTrader przyjmuje w 35=H wyłącznie ClOrdID (11); tag 55 dostaje
/// "Tag not defined for this message type" (zweryfikowane drylem
/// 2026-07-17 — reject maskował wtedy zlecenie WYPEŁNIONE).
fn status_request_body(intent: &Intent) -> Vec<(u32, String)> {
    vec![(11, intent.cl_ord_id.clone())]
}

// -------------------------------- sesja TRADE -------------------------------

async fn connect_trade(fx: &FixSection) -> Result<(FixSender, FixReceiver)> {
    check_allowlist(&fx.host, &fx.username)?;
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
        let msg = next_msg(&tx, &mut rx)
            .await
            .context("czekanie na logon TRADE")?;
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
        let msg = next_msg(tx, rx)
            .await
            .context("czekanie na PositionReport")?;
        if msg.msg_type() != "AP" {
            warn!("pozycje: ignoruję {} ({:?})", msg.msg_type(), msg.get(58));
            continue;
        }
        if msg.get(710) != Some(req_id.as_str()) {
            continue;
        }
        if msg.get(728) == Some("2") {
            return Ok(out);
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

/// Wysyła market i czeka na terminalny ExecutionReport. KAŻDY krok audytowany.
/// Błąd/timeout PO wysłaniu = wpis "uncertain" i twarda odmowa ponawiania.
///
/// Osiem argumentów to świadomy wybór: sklejenie ich w strukturę „parametry
/// zlecenia" schowałoby przed czytelnikiem, że każdy z nich trafia do audytu
/// PRZED wysłaniem — a to jest kontrakt bezpieczeństwa tej funkcji.
#[allow(clippy::too_many_arguments)]
async fn send_market(
    tx: &FixSender,
    rx: &mut FixReceiver,
    audit: &Audit,
    cmd: &str,
    symbol_id: i64,
    side: &str,
    qty: f64,
    close_pos: Option<&str>,
) -> Result<(String, Option<String>)> {
    let cl_ord_id = format!("ql-{}", chrono::Utc::now().timestamp_millis());
    audit.append(json!({
        "event": "intent", "cmd": cmd, "cl_ord_id": cl_ord_id,
        "symbol_id": symbol_id, "side": side, "qty": qty,
        "close_pos": close_pos,
    }))?;
    tx.send("D", order_body(&cl_ord_id, symbol_id, side, qty, close_pos))
        .await?;

    // Wstrzykiwanie awarii do testów kontraktu bezpieczeństwa (ta sama
    // ścieżka błędu co realny timeout/zerwanie sieci PO wysłaniu 35=D):
    // QL_CHAOS=drop-after-send symuluje śmierć łącza przed ExecutionReport.
    let result = if std::env::var("QL_CHAOS").as_deref() == Ok("drop-after-send") {
        Err(anyhow::anyhow!(
            "CHAOS: symulowane zerwanie sieci po wysłaniu 35=D"
        ))
    } else {
        wait_terminal(tx, rx, audit, &cl_ord_id).await
    };
    match result {
        Ok((status, pos_id)) => {
            audit.append(json!({
                "event": "outcome", "cl_ord_id": cl_ord_id,
                "status": status, "pos_id": pos_id,
            }))?;
            Ok((status, pos_id))
        }
        Err(e) => {
            audit.append(json!({
                "event": "uncertain", "cl_ord_id": cl_ord_id,
                "note": format!("{e:#}"),
            }))?;
            bail!(
                "STAN NIEPEWNY dla {cl_ord_id}: {e:#}\n\
                 NIE PONAWIAJ zlecenia. Uruchom: trader <config> reconcile"
            );
        }
    }
}

/// Interpretacja pojedynczej wiadomości podczas czekania na wynik zlecenia
/// `cl_ord_id` — czysta funkcja, testowalna bez sieci (scenariusz partial
/// fill: 39=1 NIE kończy czekania, dopiero status terminalny).
#[derive(Debug, PartialEq)]
enum ExecStep {
    /// Nie nasze / nieistotne — czekamy dalej.
    Ignored,
    /// ExecutionReport naszego zlecenia.
    Progress {
        status: String,
        pos_id: Option<String>,
        terminal: bool,
    },
    /// Reject sesyjny/biznesowy (35=3/j) — twardy błąd.
    Reject(String),
}

fn classify_exec(msg: &RawMsg, cl_ord_id: &str) -> ExecStep {
    match msg.msg_type() {
        "8" => {
            if msg.get(11) != Some(cl_ord_id) {
                return ExecStep::Ignored;
            }
            let status = msg.get(39).unwrap_or("?").to_string();
            ExecStep::Progress {
                terminal: is_terminal(&status),
                pos_id: msg.get(721).map(str::to_string),
                status,
            }
        }
        "3" | "j" => ExecStep::Reject(msg.get(58).unwrap_or("-").to_string()),
        _ => ExecStep::Ignored,
    }
}

async fn wait_terminal(
    tx: &FixSender,
    rx: &mut FixReceiver,
    audit: &Audit,
    cl_ord_id: &str,
) -> Result<(String, Option<String>)> {
    let mut pos_id: Option<String> = None;
    loop {
        let msg = next_msg(tx, rx)
            .await
            .context("czekanie na ExecutionReport")?;
        match classify_exec(&msg, cl_ord_id) {
            ExecStep::Ignored => {
                if msg.msg_type() != "8" {
                    warn!("zlecenie: ignoruję {}", msg.msg_type());
                }
            }
            ExecStep::Reject(text) => bail!("reject zlecenia: {text}"),
            ExecStep::Progress {
                status,
                pos_id: msg_pos,
                terminal,
            } => {
                if msg_pos.is_some() {
                    pos_id = msg_pos;
                }
                audit.append(json!({
                    "event": "exec", "cl_ord_id": cl_ord_id,
                    "status": status, "exec_type": msg.get(150),
                    "cum_qty": msg.get(14), "avg_px": msg.get(6),
                    "pos_id": msg.get(721), "text": msg.get(58),
                }))?;
                println!(
                    "  exec: OrdStatus={} ExecType={} CumQty={} AvgPx={} pos={} text={}",
                    status,
                    msg.get(150).unwrap_or("-"),
                    msg.get(14).unwrap_or("-"),
                    msg.get(6).unwrap_or("-"),
                    msg.get(721).unwrap_or("-"),
                    msg.get(58).unwrap_or("-"),
                );
                if terminal {
                    return Ok((status, pos_id));
                }
            }
        }
    }
}

/// Bramka przed OTWARCIEM (zamknięć nie blokujemy — redukują ryzyko):
/// kill-switch, niepewne stany, limit dzienny, limit otwartych pozycji.
async fn open_gate(
    audit: &Audit,
    limits: &TraderSection,
    tx: &FixSender,
    rx: &mut FixReceiver,
) -> Result<Vec<Position>> {
    ensure_no_kill_switch()?;
    let text = audit.read();
    let unresolved = unresolved_intents(&text);
    ensure!(
        unresolved.is_empty(),
        "w audycie {} niepewnych zleceń ({:?}) — najpierw: trader <config> reconcile",
        unresolved.len(),
        unresolved
            .iter()
            .map(|i| i.cl_ord_id.clone())
            .collect::<Vec<_>>()
    );
    let today = intents_on_day(&text, &today_utc());
    ensure!(
        today < limits.max_daily_orders,
        "limit dzienny {} zleceń wyczerpany ({today}) — podnieś [trader].max_daily_orders w configu",
        limits.max_daily_orders
    );
    let positions = fetch_positions(tx, rx).await?;
    ensure!(
        positions.len() < limits.max_open_positions,
        "limit {} otwartych pozycji osiągnięty ({}) — podnieś [trader].max_open_positions w configu",
        limits.max_open_positions,
        positions.len()
    );
    Ok(positions)
}

// -------------------------------- reconcile ---------------------------------

async fn reconcile(
    audit: &Audit,
    tx: &FixSender,
    rx: &mut FixReceiver,
    sym: &SymbolMap,
) -> Result<()> {
    let unresolved = unresolved_intents(&audit.read());
    if unresolved.is_empty() {
        println!("audyt czysty: brak niepewnych zleceń");
    }
    for intent in &unresolved {
        println!("wyjaśniam {} (35=H)…", intent.cl_ord_id);
        tx.send("H", status_request_body(intent)).await?;
        loop {
            let msg = next_msg(tx, rx)
                .await
                .context("czekanie na status zlecenia")?;
            match msg.msg_type() {
                "8" => {
                    if msg.get(11) != Some(intent.cl_ord_id.as_str()) {
                        continue;
                    }
                    let status = msg.get(39).unwrap_or("?").to_string();
                    println!(
                        "  {} → OrdStatus={} CumQty={} AvgPx={} pos={}",
                        intent.cl_ord_id,
                        status,
                        msg.get(14).unwrap_or("-"),
                        msg.get(6).unwrap_or("-"),
                        msg.get(721).unwrap_or("-"),
                    );
                    audit.append(json!({
                        "event": "outcome", "cl_ord_id": intent.cl_ord_id,
                        "status": status, "pos_id": msg.get(721),
                        "note": "reconcile 35=H",
                    }))?;
                    break;
                }
                "3" | "j" => {
                    let text = msg.get(58).unwrap_or("-");
                    if text.starts_with("ORDER_NOT_FOUND") {
                        // Jedyny reject rozstrzygalny bezpiecznie: serwer
                        // potwierdza, że zlecenia nie ma → nigdy nie dotarło.
                        println!(
                            "  {} → ORDER_NOT_FOUND — uznaję za NIEwysłane",
                            intent.cl_ord_id
                        );
                        audit.append(json!({
                            "event": "outcome", "cl_ord_id": intent.cl_ord_id,
                            "status": "8", "note": "reconcile: ORDER_NOT_FOUND",
                        }))?;
                    } else {
                        // Inny reject może dotyczyć NASZEGO 35=H (np. zły
                        // tag), nie losu zlecenia — dryl 2026-07-17: taki
                        // reject maskował zlecenie WYPEŁNIONE. Nie
                        // rozstrzygamy: intencja zostaje niepewna, otwarcia
                        // dalej zablokowane.
                        println!(
                            "  {} → reject 35=H ({text}) — NIE rozstrzygam; \
                             sprawdź pozycje niżej i wyjaśnij ręcznie",
                            intent.cl_ord_id
                        );
                        audit.append(json!({
                            "event": "reconcile_reject", "cl_ord_id": intent.cl_ord_id,
                            "text": text,
                        }))?;
                    }
                    break;
                }
                other => warn!("reconcile: ignoruję {other}"),
            }
        }
    }
    println!("== pozycje po rekonsyliacji ==");
    let positions = fetch_positions(tx, rx).await?;
    print_positions(&positions, sym);
    Ok(())
}

// ---------------------------------- main ------------------------------------

fn usage() -> ! {
    eprintln!(
        "użycie: trader <config.toml> <positions|open|close|reconcile|smoke> [args]\n\
         \n  positions\n  open <SYMBOL> <buy|sell> <qty> [--close <pos_id>]\n  \
         close <pos_id>\n  reconcile\n  smoke\n\
         \nopcje: --symbols <plik.tsv>  (domyślnie data/ticks/fix_symbols.tsv)\n       \
         --audit <plik.jsonl>  (domyślnie data/trader_audit.jsonl)"
    );
    std::process::exit(2);
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env().unwrap_or_else(|_| "info".into()),
        )
        .init();

    let mut args: Vec<String> = std::env::args().skip(1).collect();
    let mut symbols_path = "data/ticks/fix_symbols.tsv".to_string();
    let mut audit_path = "data/trader_audit.jsonl".to_string();
    for (flag, target) in [
        ("--symbols", &mut symbols_path),
        ("--audit", &mut audit_path),
    ] {
        if let Some(i) = args.iter().position(|a| a == flag) {
            ensure!(i + 1 < args.len(), "{flag} wymaga ścieżki");
            *target = args.remove(i + 1);
            args.remove(i);
        }
    }
    if args.len() < 2 {
        usage();
    }
    let cfg: Cfg = toml::from_str(
        &std::fs::read_to_string(&args[0]).with_context(|| format!("brak configu: {}", args[0]))?,
    )
    .context("parsowanie configu")?;
    let sym = SymbolMap::load(&symbols_path)?;
    let audit = Audit::open(&audit_path)?;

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
            if close_pos.is_none() {
                open_gate(&audit, &cfg.trader, &tx, &mut rx).await?;
            }
            let (status, pos) = send_market(
                &tx,
                &mut rx,
                &audit,
                "open",
                sym.id(&symbol)?,
                side,
                qty,
                close_pos.as_deref(),
            )
            .await?;
            println!(
                "wynik: OrdStatus={status} pos_id={}",
                pos.as_deref().unwrap_or("-")
            );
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
                &audit,
                "close",
                p.symbol_id,
                close_side(p.long),
                p.qty(),
                Some(&p.id),
            )
            .await?;
            println!("zamknięcie: OrdStatus={status}");
        }
        "reconcile" => {
            let (tx, mut rx) = connect_trade(&cfg.fix).await?;
            reconcile(&audit, &tx, &mut rx, &sym).await?;
        }
        "smoke" => {
            let (tx, mut rx) = connect_trade(&cfg.fix).await?;
            println!("== 1. pozycje przed ==");
            let before = open_gate(&audit, &cfg.trader, &tx, &mut rx).await?;
            print_positions(&before, &sym);

            println!("== 2. otwieram XAUUSD BUY qty=1 (mikro) ==");
            let (status, pos) = send_market(
                &tx,
                &mut rx,
                &audit,
                "smoke-open",
                sym.id("XAUUSD")?,
                "1",
                1.0,
                None,
            )
            .await?;
            ensure!(
                status == "2",
                "otwarcie nie wypełnione (OrdStatus={status})"
            );
            let pos_id = pos.context("brak pos_id w raporcie otwarcia")?;

            // Od tego miejsca pozycja ISTNIEJE — każda ścieżka błędu próbuje
            // ją awaryjnie zamknąć, żeby smoke nie zostawiał ogona.
            let result: Result<()> = async {
                println!("== 3. pozycje po otwarciu ==");
                let after = fetch_positions(&tx, &mut rx).await?;
                print_positions(&after, &sym);
                let new_pos = after
                    .iter()
                    .find(|p| p.id == pos_id)
                    .context("świeża pozycja nieobecna w AP")?;
                let vol = new_pos.qty();
                ensure!(
                    (vol - 1.0).abs() < 1e-9,
                    "wolumen pozycji {vol} != wysłane 1 — INTERPRETACJA JEDNOSTEK?!"
                );
                println!("== 4. zamykam pozycję {pos_id} ==");
                let (status, _) = send_market(
                    &tx,
                    &mut rx,
                    &audit,
                    "smoke-close",
                    new_pos.symbol_id,
                    close_side(new_pos.long),
                    vol,
                    Some(&pos_id),
                )
                .await?;
                ensure!(
                    status == "2",
                    "zamknięcie nie wypełnione (OrdStatus={status})"
                );
                Ok(())
            }
            .await;

            if let Err(e) = result {
                warn!("smoke: błąd po otwarciu ({e:#}) — awaryjne zamknięcie {pos_id}");
                let rescue = send_market(
                    &tx,
                    &mut rx,
                    &audit,
                    "smoke-rescue",
                    sym.id("XAUUSD")?,
                    "2",
                    1.0,
                    Some(&pos_id),
                )
                .await;
                match rescue {
                    Ok((s, _)) => bail!("smoke padł ({e:#}); rescue-close OrdStatus={s}"),
                    Err(re) => bail!(
                        "smoke padł ({e:#}); RESCUE TEŻ PADŁ ({re:#}) — pozycja {pos_id} \
                         może być otwarta: trader <config> reconcile"
                    ),
                }
            }

            println!("== 5. pozycje po zamknięciu ==");
            let end = fetch_positions(&tx, &mut rx).await?;
            print_positions(&end, &sym);
            ensure!(
                !end.iter().any(|p| p.id == pos_id),
                "pozycja {pos_id} nadal otwarta!"
            );
            println!(
                "SMOKE OK: cykl otwórz→zweryfikuj→zamknij przeszedł (audyt: {}).",
                audit.path.display()
            );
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
    fn allowlista_wymaga_dokladnej_pary_host_konto() {
        assert!(check_allowlist("demo-uk-eqx-01.p.c-trader.com", "4249985").is_ok());
        assert!(check_allowlist("demo-uk-eqx-01.p.c-trader.com", "1111111").is_err());
        assert!(check_allowlist("live-uk-eqx-01.p.c-trader.com", "4249985").is_err());
        assert!(
            check_allowlist("evil-demo.example.com", "4249985").is_err(),
            "substring 'demo' w hoście NIE wystarcza"
        );
    }

    #[test]
    fn sufity_wolumenu_znane_symbole_i_odmowa_nieznanych() {
        assert!(check_qty("XAUUSD", 20.0).is_ok());
        assert!(check_qty("XAUUSD", 20.01).is_err());
        assert!(check_qty("XAUUSD", 0.0).is_err());
        assert!(check_qty("EURUSD", 100_000.0).is_ok());
        assert!(
            check_qty("GBPJPY", 0.01).is_err(),
            "symbol spoza listy = odmowa"
        );
    }

    #[test]
    fn domyslne_limity_sa_szerokie() {
        let t = TraderSection::default();
        assert_eq!(t.max_open_positions, 50);
        assert_eq!(t.max_daily_orders, 500);
    }

    #[test]
    fn strona_zamykajaca_jest_przeciwna() {
        assert_eq!(close_side(1.0), "2");
        assert_eq!(close_side(0.0), "1");
    }

    #[test]
    fn tresc_zlecenia_ma_wymagane_tagi_i_721_przy_zamknieciu() {
        let body = order_body("ql-1", 41, "1", 1.0, None);
        let get = |t: u32| body.iter().find(|(x, _)| *x == t).map(|(_, v)| v.as_str());
        assert_eq!(get(11), Some("ql-1"));
        assert_eq!(get(55), Some("41"));
        assert_eq!(get(40), Some("1"));
        assert!(get(60).is_some());
        assert!(get(721).is_none());
        let body = order_body("ql-2", 41, "2", 1.0, Some("12345"));
        assert!(body.iter().any(|(t, v)| *t == 721 && v == "12345"));
    }

    #[test]
    fn niepewne_zlecenia_to_intencje_bez_terminalnego_wyniku() {
        let audit = r#"{"event":"intent","cl_ord_id":"a","symbol_id":41,"side":"1","ts_ms":1}
{"event":"exec","cl_ord_id":"a","status":"0","ts_ms":2}
{"event":"outcome","cl_ord_id":"a","status":"2","ts_ms":3}
{"event":"intent","cl_ord_id":"b","symbol_id":41,"side":"2","ts_ms":4}
{"event":"uncertain","cl_ord_id":"b","ts_ms":5}
{"event":"intent","cl_ord_id":"c","symbol_id":1,"side":"1","ts_ms":6}
{"event":"outcome","cl_ord_id":"c","status":"0","ts_ms":7}"#;
        let u = unresolved_intents(audit);
        let ids: Vec<_> = u.iter().map(|i| i.cl_ord_id.as_str()).collect();
        assert_eq!(
            ids,
            vec!["b", "c"],
            "a rozwiązane; b niepewne; c bez statusu terminalnego"
        );
        assert_eq!(u[0].symbol_id, 41);
        assert_eq!(u[0].side, "2");
    }

    #[test]
    fn limit_dzienny_liczy_tylko_intencje_z_danego_dnia_utc() {
        // 1784300400000 ms = 2026-07-17 ~15:00 UTC; 1784214000000 = 2026-07-16
        let audit = r#"{"event":"intent","cl_ord_id":"a","ts_ms":1784300400000}
{"event":"intent","cl_ord_id":"b","ts_ms":1784214000000}
{"event":"exec","cl_ord_id":"a","status":"2","ts_ms":1784300400001}"#;
        assert_eq!(intents_on_day(audit, "2026-07-17"), 1);
        assert_eq!(intents_on_day(audit, "2026-07-16"), 1);
        assert_eq!(intents_on_day(audit, "2026-07-15"), 0);
    }

    /// ExecutionReport zbudowany prawdziwym enkoderem ramek FIX.
    fn exec_report(fields: &[(u32, &str)]) -> RawMsg {
        let body: Vec<(u32, String)> = fields.iter().map(|(t, v)| (*t, v.to_string())).collect();
        let frame = fix::msg::build("8", 7, "sender", "cServer", "TRADE", "TRADE", &body);
        fix::msg::parse(&frame)
    }

    #[test]
    fn partial_fill_nie_konczy_czekania_dopiero_status_terminalny() {
        // 39=1 (partially filled) — czekamy dalej, pos_id już znany.
        let partial = exec_report(&[(11, "ql-1"), (39, "1"), (150, "F"), (721, "555")]);
        assert_eq!(
            classify_exec(&partial, "ql-1"),
            ExecStep::Progress {
                status: "1".into(),
                pos_id: Some("555".into()),
                terminal: false,
            }
        );
        // 39=2 (filled) — terminalny.
        let filled = exec_report(&[(11, "ql-1"), (39, "2"), (150, "F"), (721, "555")]);
        assert_eq!(
            classify_exec(&filled, "ql-1"),
            ExecStep::Progress {
                status: "2".into(),
                pos_id: Some("555".into()),
                terminal: true,
            }
        );
    }

    #[test]
    fn cudze_zlecenia_i_inne_typy_sa_ignorowane() {
        let foreign = exec_report(&[(11, "ql-OBCE"), (39, "2")]);
        assert_eq!(classify_exec(&foreign, "ql-1"), ExecStep::Ignored);
        let heartbeat = fix::msg::parse(&fix::msg::build(
            "0",
            8,
            "sender",
            "cServer",
            "TRADE",
            "TRADE",
            &[],
        ));
        assert_eq!(classify_exec(&heartbeat, "ql-1"), ExecStep::Ignored);
    }

    #[test]
    fn reject_sesyjny_przerywa_z_tekstem() {
        let rej = fix::msg::parse(&fix::msg::build(
            "3",
            9,
            "sender",
            "cServer",
            "TRADE",
            "TRADE",
            &[(58, "bad order".to_string())],
        ));
        assert_eq!(
            classify_exec(&rej, "ql-1"),
            ExecStep::Reject("bad order".into())
        );
    }

    #[test]
    fn statusy_terminalne() {
        for s in ["2", "8", "4", "C"] {
            assert!(is_terminal(s));
        }
        for s in ["0", "1", "?", ""] {
            assert!(!is_terminal(s));
        }
    }

    #[test]
    fn mapa_symboli_parsuje_tsv_w_obie_strony() {
        let map = SymbolMap::parse("1\tEURUSD\n41\tXAUUSD\n");
        assert_eq!(map.by_name.get("XAUUSD"), Some(&41));
        assert_eq!(map.name(1), "EURUSD");
        assert_eq!(map.name(777), "#777");
    }
}
