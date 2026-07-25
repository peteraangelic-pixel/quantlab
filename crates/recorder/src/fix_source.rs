//! Źródło: cTrader FIX API, sesja QUOTE. Działa na hasło konta — bez
//! czekania na zatwierdzenie aplikacji Open API.
//!
//! Odporność (incydent 2026-07-16, 15 h utraconych danych): zerwane
//! połączenie, logout serwera ani cisza na łączu NIE kończą procesu.
//! Zewnętrzna pętla w [`run`] ponawia sesję z backoffem wykładniczym,
//! a `TickSink` przeżywa reconnecty — plik bieżącej godziny nie przepada.
//! Fatalne (kod wyjścia ≠ 0, restart robi Harmonogram): odrzucony logon
//! zanim JAKAKOLWIEK sesja się powiodła (złe hasło — nie młócimy brokera),
//! błędy konfiguracji symboli i błędy zapisu na dysk.

use std::collections::HashMap;
use std::time::{Duration, Instant};

use anyhow::{anyhow, Context, Result};
use fix::{parse_sending_time, FixConfig, FixReceiver, FixSender, RawMsg};
use tracing::{error, info, warn};

use crate::config::{Config, FixSection};
use crate::now_ms;
use crate::sink::{TickRow, TickSink, PRICE_SCALE};

/// Backoff: 1 s, 2 s, 4 s, … aż do sufitu.
const RECONNECT_BASE_SECS: u64 = 1;
const RECONNECT_CAP_SECS: u64 = 60;
/// Sesja żyjąca co najmniej tyle uznawana jest za zdrową — backoff wraca
/// do początku (krótkie życie sesji = problem trwały, nie zwalniamy tempa).
const HEALTHY_SESSION: Duration = Duration::from_secs(60);
/// Serwer przy pustym rynku i tak śle heartbeat co ~30 s. Brak JAKIEJKOLWIEK
/// wiadomości przez 3 interwały = martwe TCP (dla Harmonogramu proces jest
/// wtedy żywy, więc bez tego watchdoga nic by nas nie wskrzesiło).
const READ_IDLE_TIMEOUT: Duration = Duration::from_secs(90);

fn backoff_delay(attempt: u32) -> Duration {
    let secs = RECONNECT_BASE_SECS
        .saturating_mul(1u64 << attempt.min(30))
        .min(RECONNECT_CAP_SECS);
    Duration::from_secs(secs)
}

/// Koniec sesji: `fatal` kończy proces (kod ≠ 0), reszta idzie w reconnect.
struct SessionEnd {
    fatal: bool,
    err: anyhow::Error,
}

fn retry(err: anyhow::Error) -> SessionEnd {
    SessionEnd { fatal: false, err }
}

fn fatal(err: anyhow::Error) -> SessionEnd {
    SessionEnd { fatal: true, err }
}

/// Odrzucenie logonu: przy pierwszym łączeniu to niemal na pewno złe dane
/// logowania (fatalne), ale gdy wcześniej logon przechodził — to serwis
/// po stronie brokera i wracamy przez backoff.
fn logon_reject(ever_logged_on: bool, reason: &str) -> SessionEnd {
    let err = anyhow!("FIX: serwer odrzucił logon: {reason}");
    if ever_logged_on {
        retry(err)
    } else {
        fatal(err.context("logon nigdy nie przeszedł — sprawdź [fix] w configu"))
    }
}

/// Rozwiązane mapowanie symboli — trzymane między sesjami, żeby reconnect
/// nie czekał na SecurityList (mniej straconych ticków).
struct SymbolMap {
    ids: Vec<i64>,
    id_to_name: HashMap<i64, String>,
}

struct MdEntry {
    side: char, // '0' bid, '1' ask
    symbol_id: Option<i64>,
    price: Option<f64>,
    vol: Option<f64>,
}

/// Wyciąga wpisy market data z W (snapshot) i X (incremental).
/// Pola grup idą sekwencyjnie, więc parsujemy stanowo w kolejności.
fn md_entries(msg: &RawMsg) -> Vec<MdEntry> {
    let mut entries: Vec<MdEntry> = Vec::new();
    let mut msg_symbol: Option<i64> = None;
    let mut open: Option<MdEntry> = None;
    for (tag, val) in &msg.fields {
        match tag {
            55 => {
                let id = val.parse::<i64>().ok();
                match open.as_mut() {
                    Some(e) => e.symbol_id = id,
                    None => msg_symbol = id,
                }
            }
            269 => {
                if let Some(e) = open.take() {
                    entries.push(e);
                }
                open = Some(MdEntry {
                    side: val.chars().next().unwrap_or('?'),
                    symbol_id: msg_symbol,
                    price: None,
                    vol: None,
                });
            }
            270 => {
                if let Some(e) = open.as_mut() {
                    e.price = val.parse().ok();
                }
            }
            271 => {
                if let Some(e) = open.as_mut() {
                    e.vol = val.parse().ok();
                }
            }
            _ => {}
        }
    }
    if let Some(e) = open.take() {
        entries.push(e);
    }
    entries
}

/// SecurityList (y): wpisy zaczynają się od 55 (ID); nazwa w 1007
/// (rozszerzenie cTradera) lub 107 (SecurityDesc).
fn security_list_names(msg: &RawMsg) -> Vec<(i64, Option<String>)> {
    let mut out: Vec<(i64, Option<String>)> = Vec::new();
    for (tag, val) in &msg.fields {
        match tag {
            55 => {
                if let Ok(id) = val.parse::<i64>() {
                    out.push((id, None));
                }
            }
            1007 | 107 => {
                if let Some(last) = out.last_mut() {
                    if last.1.is_none() {
                        last.1 = Some(val.clone());
                    }
                }
            }
            _ => {}
        }
    }
    out
}

/// Task heartbeatu ubijany razem z sesją — bez tego przy reconnectach
/// zbierałyby się osierocone taski młócące martwe łącze.
struct AbortOnDrop(tokio::task::JoinHandle<()>);

impl Drop for AbortOnDrop {
    fn drop(&mut self) {
        self.0.abort();
    }
}

pub async fn run(cfg: Config) -> Result<()> {
    let f = cfg
        .fix
        .as_ref()
        .context("brak sekcji [fix] w configu — patrz config/recorder.example.toml")?;
    anyhow::ensure!(
        !f.password.is_empty(),
        "puste pole `password` w [fix] — wpisz hasło konta cTrader (demo)"
    );

    let fix_cfg = FixConfig {
        host: f.host.clone(),
        port: f.port,
        sender_comp_id: f.sender_comp_id.clone(),
        target_comp_id: f.target_comp_id.clone(),
        sub_id: "QUOTE".into(),
        username: f.username.clone(),
        password: f.password.clone(),
        heartbeat_secs: 30,
    };

    let mut sink = TickSink::new(&cfg.out_dir, cfg.flush_rows)?;
    let mut symbols: Option<SymbolMap> = None;
    let mut ever_logged_on = false;
    let mut attempt: u32 = 0;

    let result = loop {
        let started = Instant::now();
        let end = tokio::select! {
            end = run_session(&cfg, f, &fix_cfg, &mut sink, &mut symbols, &mut ever_logged_on) => end,
            _ = tokio::signal::ctrl_c() => {
                info!("Ctrl+C — zamykam");
                break Ok(());
            }
        };
        if end.fatal {
            break Err(end.err);
        }
        error!("FIX: sesja przerwana: {:#}", end.err);
        if started.elapsed() >= HEALTHY_SESSION {
            attempt = 0;
        }
        let delay = backoff_delay(attempt);
        attempt = attempt.saturating_add(1);
        warn!("FIX: ponowne łączenie za {} s", delay.as_secs());
        tokio::select! {
            _ = tokio::time::sleep(delay) => {}
            _ = tokio::signal::ctrl_c() => {
                info!("Ctrl+C — zamykam");
                break Ok(());
            }
        }
    };

    let rows = sink.close()?;
    info!("zapisano łącznie {rows} ticków");
    result
}

/// Jedna sesja FIX: connect → logon → (SecurityList przy pierwszym razie)
/// → subskrypcja → pompowanie ticków do sinka. Kończy się WYŁĄCZNIE błędem
/// (Ctrl+C przerywa ją z zewnątrz przez select w [`run`]).
async fn run_session(
    cfg: &Config,
    f: &FixSection,
    fix_cfg: &FixConfig,
    sink: &mut TickSink,
    symbols: &mut Option<SymbolMap>,
    ever_logged_on: &mut bool,
) -> SessionEnd {
    info!("FIX: łączenie z {}:{}", fix_cfg.host, fix_cfg.port);
    let (tx, mut rx) = match fix::connect(fix_cfg).await {
        Ok(pair) => pair,
        Err(e) => return retry(e),
    };
    if let Err(e) = tx.logon(fix_cfg).await {
        return retry(e);
    }

    // Czekamy na potwierdzenie logonu.
    loop {
        let msg = match tokio::time::timeout(Duration::from_secs(15), rx.next()).await {
            Err(_) => return retry(anyhow!("timeout logonu FIX (15 s)")),
            Ok(Err(e)) => return retry(e.context("połączenie przerwane w trakcie logonu")),
            Ok(Ok(m)) => m,
        };
        match msg.msg_type() {
            "A" => {
                info!("FIX: zalogowano (QUOTE)");
                *ever_logged_on = true;
                break;
            }
            "5" | "3" => {
                return logon_reject(*ever_logged_on, msg.get(58).unwrap_or("(brak powodu)"))
            }
            other => warn!("FIX: nieoczekiwany typ {other} przed logonem"),
        }
    }

    // Mapowanie symboli: z cache poprzedniej sesji albo SecurityList.
    if symbols.is_none() {
        match resolve_symbols(cfg, f, &tx, &mut rx).await {
            Ok(m) => *symbols = Some(m),
            Err(end) => return end,
        }
    }
    let map = symbols
        .as_ref()
        .expect("mapowanie symboli przed chwilą ustalone");

    info!(
        "FIX: subskrybuję {} symboli: {:?}",
        map.ids.len(),
        cfg.symbols
    );
    if let Err(e) = tx.market_data_request("md-1", &map.ids).await {
        return retry(e);
    }

    // Heartbeat co 25 s (interwał logonu: 30 s).
    let hb_tx = tx.clone();
    let _hb_guard = AbortOnDrop(tokio::spawn(async move {
        let mut interval = tokio::time::interval(Duration::from_secs(25));
        loop {
            interval.tick().await;
            if hb_tx.heartbeat(None).await.is_err() {
                break;
            }
        }
    }));

    let mut last_report = Instant::now();
    info!("nagrywanie rozpoczęte → {}", cfg.out_dir);

    loop {
        let msg = match tokio::time::timeout(READ_IDLE_TIMEOUT, rx.next()).await {
            Err(_) => {
                return retry(anyhow!(
                    "cisza na łączu > {} s (martwe TCP?)",
                    READ_IDLE_TIMEOUT.as_secs()
                ))
            }
            Ok(Err(e)) => return retry(e.context("połączenie przerwane")),
            Ok(Ok(m)) => m,
        };
        match msg.msg_type() {
            "W" | "X" => {
                let recv = now_ms();
                let event_ts = msg.get(52).and_then(parse_sending_time);
                let seq = msg.get(34).and_then(|s| s.parse::<u64>().ok());
                // Wpisy łączymy per symbol: bid+ask z jednej wiadomości
                // trafiają do jednego wiersza.
                let mut per_symbol: HashMap<i64, TickRow> = HashMap::new();
                for e in md_entries(&msg) {
                    let (Some(sym), Some(price)) = (e.symbol_id, e.price) else {
                        continue;
                    };
                    let row = per_symbol.entry(sym).or_insert_with(|| TickRow {
                        recv_ts_ms: recv,
                        event_ts_ms: event_ts,
                        symbol: map
                            .id_to_name
                            .get(&sym)
                            .cloned()
                            .unwrap_or_else(|| sym.to_string()),
                        symbol_id: sym,
                        bid_raw: None,
                        ask_raw: None,
                        bid_vol: None,
                        ask_vol: None,
                        seq,
                        src: "fix",
                    });
                    let raw = (price * PRICE_SCALE).round() as u64;
                    match e.side {
                        '0' => {
                            row.bid_raw = Some(raw);
                            row.bid_vol = e.vol;
                        }
                        '1' => {
                            row.ask_raw = Some(raw);
                            row.ask_vol = e.vol;
                        }
                        other => warn!("FIX: nieznana strona wpisu: {other}"),
                    }
                }
                for (_, row) in per_symbol {
                    // Błąd zapisu = problem lokalny (dysk); reconnect nie
                    // pomoże, a kod ≠ 0 przekaże pałeczkę Harmonogramowi.
                    if let Err(e) = sink.push(row) {
                        return fatal(e.context("zapis ticków na dysk"));
                    }
                }
                if last_report.elapsed() > Duration::from_secs(60) {
                    info!("ticków zapisanych: {}", sink.rows_written);
                    last_report = Instant::now();
                }
            }
            "1" => {
                // TestRequest — odpowiadamy heartbeatem z tym samym ID.
                let id = msg.get(112).map(str::to_string);
                if let Err(e) = tx.heartbeat(id.as_deref()).await {
                    return retry(e.context("odpowiedź na TestRequest"));
                }
            }
            "0" => {}
            "Y" => {
                // Odrzucona subskrypcja = sesja bez danych; nowa sesja
                // ponowi żądanie (backoff chroni przed młóceniem).
                return retry(anyhow!(
                    "FIX: MarketDataRequestReject: {}",
                    msg.get(58).unwrap_or("?")
                ));
            }
            "5" => {
                return retry(anyhow!(
                    "FIX: logout od serwera: {}",
                    msg.get(58).unwrap_or("?")
                ))
            }
            t => warn!("FIX: nieobsługiwany typ wiadomości: {t}"),
        }
    }
}

/// Nazwy z configu → numeryczne ID: ręczne nadpisania + SecurityList.
/// Błędy konfiguracyjne (żaden symbol nie znaleziony) są fatalne; kłopoty
/// z samym SecurityList — do ponowienia.
async fn resolve_symbols(
    cfg: &Config,
    f: &FixSection,
    tx: &FixSender,
    rx: &mut FixReceiver,
) -> Result<SymbolMap, SessionEnd> {
    let mut name_to_id: HashMap<String, i64> = f
        .symbol_ids
        .iter()
        .map(|(k, v)| (k.to_uppercase(), *v))
        .collect();
    if name_to_id.len() < cfg.symbols.len() {
        if let Err(e) = tx.security_list().await {
            return Err(retry(e));
        }
        let msg = match tokio::time::timeout(Duration::from_secs(15), async {
            loop {
                let m = rx.next().await?;
                match m.msg_type() {
                    "y" => return anyhow::Ok(m),
                    "0" | "1" => continue,
                    "3" | "j" => {
                        anyhow::bail!("FIX: SecurityList odrzucony: {}", m.get(58).unwrap_or("?"))
                    }
                    t => {
                        warn!("FIX: pomijam {t} w oczekiwaniu na SecurityList");
                        continue;
                    }
                }
            }
        })
        .await
        {
            Err(_) => return Err(retry(anyhow!("timeout SecurityList (15 s)"))),
            Ok(Err(e)) => return Err(retry(e)),
            Ok(Ok(m)) => m,
        };

        let listed = security_list_names(&msg);
        // Pełny zrzut do pliku — do ręcznej inspekcji nazw.
        let dump = listed
            .iter()
            .map(|(id, n)| format!("{id}\t{}", n.as_deref().unwrap_or("?")))
            .collect::<Vec<_>>()
            .join("\n");
        if let Err(e) = std::fs::create_dir_all(&cfg.out_dir) {
            return Err(fatal(e.into()));
        }
        let dump_path = format!("{}/fix_symbols.tsv", cfg.out_dir);
        if let Err(e) = std::fs::write(&dump_path, dump) {
            return Err(fatal(e.into()));
        }
        info!(
            "FIX: SecurityList — {} symboli (zrzut: {dump_path})",
            listed.len()
        );
        for (id, name) in listed {
            if let Some(n) = name {
                name_to_id.entry(n.to_uppercase()).or_insert(id);
            }
        }
    }

    let mut ids = Vec::new();
    let mut id_to_name: HashMap<i64, String> = HashMap::new();
    let mut missing = Vec::new();
    for name in &cfg.symbols {
        let upper = name.to_uppercase();
        match name_to_id.get(&upper) {
            Some(&id) => {
                ids.push(id);
                id_to_name.insert(id, upper);
            }
            None => missing.push(name.clone()),
        }
    }
    if !missing.is_empty() {
        warn!(
            "symbole nieznalezione w SecurityList (pomijam): {missing:?} — \
             sprawdź zrzut {}/fix_symbols.tsv albo dodaj [fix.symbol_ids] w configu",
            cfg.out_dir
        );
    }
    if ids.is_empty() {
        return Err(fatal(anyhow!(
            "żaden symbol z configu nie został znaleziony — sprawdź {}/fix_symbols.tsv",
            cfg.out_dir
        )));
    }
    Ok(SymbolMap { ids, id_to_name })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backoff_rosnie_wykladniczo_do_sufitu() {
        assert_eq!(backoff_delay(0), Duration::from_secs(1));
        assert_eq!(backoff_delay(1), Duration::from_secs(2));
        assert_eq!(backoff_delay(2), Duration::from_secs(4));
        assert_eq!(backoff_delay(5), Duration::from_secs(32));
        assert_eq!(backoff_delay(6), Duration::from_secs(60)); // 64 → cap
        assert_eq!(backoff_delay(30), Duration::from_secs(60));
        assert_eq!(backoff_delay(u32::MAX), Duration::from_secs(60)); // bez overflow
    }

    #[test]
    fn odrzucony_logon_fatalny_tylko_przed_pierwszym_sukcesem() {
        assert!(logon_reject(false, "invalid credentials").fatal);
        assert!(!logon_reject(true, "server maintenance").fatal);
    }

    fn raw(fields: Vec<(u32, &str)>) -> RawMsg {
        RawMsg {
            fields: fields
                .into_iter()
                .map(|(t, v)| (t, v.to_string()))
                .collect(),
        }
    }

    #[test]
    fn md_entries_laczy_strony_i_symbol_naglowka() {
        // Incremental X: symbol per wpis (55 wewnątrz grupy).
        let msg = raw(vec![
            (269, "0"),
            (55, "41"),
            (270, "2431.55"),
            (271, "5.0"),
            (269, "1"),
            (55, "41"),
            (270, "2431.72"),
        ]);
        let entries = md_entries(&msg);
        assert_eq!(entries.len(), 2);
        assert_eq!(entries[0].side, '0');
        assert_eq!(entries[0].symbol_id, Some(41));
        assert_eq!(entries[0].price, Some(2431.55));
        assert_eq!(entries[0].vol, Some(5.0));
        assert_eq!(entries[1].side, '1');
        assert_eq!(entries[1].price, Some(2431.72));

        // Snapshot W: symbol raz w nagłówku (55 przed pierwszym 269).
        let msg = raw(vec![(55, "1"), (269, "0"), (270, "1.0812")]);
        let entries = md_entries(&msg);
        assert_eq!(entries.len(), 1);
        assert_eq!(entries[0].symbol_id, Some(1));
    }

    #[test]
    fn security_list_parsuje_nazwy_1007_i_107() {
        let msg = raw(vec![
            (55, "41"),
            (1007, "XAUUSD"),
            (55, "1"),
            (107, "EURUSD"),
            (55, "99"),
        ]);
        let listed = security_list_names(&msg);
        assert_eq!(
            listed,
            vec![
                (41, Some("XAUUSD".to_string())),
                (1, Some("EURUSD".to_string())),
                (99, None),
            ]
        );
    }
}
