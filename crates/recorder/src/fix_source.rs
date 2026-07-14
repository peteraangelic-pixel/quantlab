//! Źródło: cTrader FIX API, sesja QUOTE. Działa na hasło konta — bez
//! czekania na zatwierdzenie aplikacji Open API.

use std::collections::HashMap;
use std::time::Duration;

use anyhow::{bail, Context, Result};
use fix::{parse_sending_time, FixConfig, RawMsg};
use tracing::{error, info, warn};

use crate::config::Config;
use crate::now_ms;
use crate::sink::{TickRow, TickSink, PRICE_SCALE};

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

pub async fn run(cfg: Config) -> Result<()> {
    let f = cfg.fix.as_ref().context(
        "brak sekcji [fix] w configu — patrz config/recorder.example.toml",
    )?;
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

    info!("FIX: łączenie z {}:{}", fix_cfg.host, fix_cfg.port);
    let (tx, mut rx) = fix::connect(&fix_cfg).await?;
    tx.logon(&fix_cfg).await?;

    // Czekamy na potwierdzenie logonu.
    loop {
        let msg = tokio::time::timeout(Duration::from_secs(15), rx.next())
            .await
            .context("timeout logonu FIX (15 s)")??;
        match msg.msg_type() {
            "A" => {
                info!("FIX: zalogowano (QUOTE)");
                break;
            }
            "5" => bail!(
                "FIX: serwer odrzucił logon: {}",
                msg.get(58).unwrap_or("(brak powodu)")
            ),
            "3" => bail!("FIX: reject: {}", msg.get(58).unwrap_or("?")),
            other => warn!("FIX: nieoczekiwany typ {other} przed logonem"),
        }
    }

    // Mapowanie symboli: SecurityList + ewentualne ręczne nadpisania.
    let mut name_to_id: HashMap<String, i64> =
        f.symbol_ids.iter().map(|(k, v)| (k.to_uppercase(), *v)).collect();
    if name_to_id.len() < cfg.symbols.len() {
        tx.security_list().await?;
        let msg = tokio::time::timeout(Duration::from_secs(15), async {
            loop {
                let m = rx.next().await?;
                match m.msg_type() {
                    "y" => return anyhow::Ok(m),
                    "0" | "1" => continue,
                    "3" | "j" => bail!(
                        "FIX: SecurityList odrzucony: {}",
                        m.get(58).unwrap_or("?")
                    ),
                    t => {
                        warn!("FIX: pomijam {t} w oczekiwaniu na SecurityList");
                        continue;
                    }
                }
            }
        })
        .await
        .context("timeout SecurityList (15 s)")??;

        let listed = security_list_names(&msg);
        // Pełny zrzut do pliku — do ręcznej inspekcji nazw.
        let dump = listed
            .iter()
            .map(|(id, n)| format!("{id}\t{}", n.as_deref().unwrap_or("?")))
            .collect::<Vec<_>>()
            .join("\n");
        std::fs::create_dir_all(&cfg.out_dir)?;
        let dump_path = format!("{}/fix_symbols.tsv", cfg.out_dir);
        std::fs::write(&dump_path, dump)?;
        info!("FIX: SecurityList — {} symboli (zrzut: {dump_path})", listed.len());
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
    anyhow::ensure!(
        !ids.is_empty(),
        "żaden symbol z configu nie został znaleziony — sprawdź {}/fix_symbols.tsv",
        cfg.out_dir
    );
    info!("FIX: subskrybuję {} symboli: {:?}", ids.len(), cfg.symbols);
    tx.market_data_request("md-1", &ids).await?;

    // Heartbeat co 25 s (interwał logonu: 30 s).
    let hb_tx = tx.clone();
    tokio::spawn(async move {
        let mut interval = tokio::time::interval(Duration::from_secs(25));
        loop {
            interval.tick().await;
            if hb_tx.heartbeat(None).await.is_err() {
                break;
            }
        }
    });

    let mut sink = TickSink::new(&cfg.out_dir, cfg.flush_rows)?;
    let mut last_report = std::time::Instant::now();
    info!("nagrywanie rozpoczęte → {}", cfg.out_dir);

    loop {
        tokio::select! {
            msg = rx.next() => {
                let msg = match msg {
                    Ok(m) => m,
                    Err(e) => {
                        error!("FIX: połączenie przerwane: {e}");
                        break;
                    }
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
                                symbol: id_to_name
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
                            sink.push(row)?;
                        }
                        if last_report.elapsed() > Duration::from_secs(60) {
                            info!("ticków zapisanych: {}", sink.rows_written);
                            last_report = std::time::Instant::now();
                        }
                    }
                    "1" => {
                        // TestRequest — odpowiadamy heartbeatem z tym samym ID.
                        let id = msg.get(112).map(str::to_string);
                        tx.heartbeat(id.as_deref()).await?;
                    }
                    "0" => {}
                    "Y" => error!(
                        "FIX: MarketDataRequestReject: {}",
                        msg.get(58).unwrap_or("?")
                    ),
                    "5" => {
                        error!("FIX: logout od serwera: {}", msg.get(58).unwrap_or("?"));
                        break;
                    }
                    t => warn!("FIX: nieobsługiwany typ wiadomości: {t}"),
                }
            }
            _ = tokio::signal::ctrl_c() => {
                info!("Ctrl+C — zamykam");
                break;
            }
        }
    }

    let rows = sink.close()?;
    info!("zapisano łącznie {rows} ticków");
    Ok(())
}
