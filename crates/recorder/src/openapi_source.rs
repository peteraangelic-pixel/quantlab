//! Źródło: cTrader Open API (wymaga zatwierdzonej aplikacji + access token).

use std::collections::HashMap;
use std::time::Duration;

use anyhow::{bail, Context, Result};
use ctrader::{connect, Event};
use tracing::{error, info, warn};

use crate::config::Config;
use crate::now_ms;
use crate::sink::{TickRow, TickSink};

pub async fn run(cfg: Config) -> Result<()> {
    let host = cfg.host.as_deref().context("brak pola `host` (openapi)")?;
    let port = cfg.port.context("brak pola `port` (openapi)")?;
    let client_id = cfg.client_id.as_deref().context("brak `client_id`")?;
    let client_secret = cfg
        .client_secret
        .as_deref()
        .context("brak `client_secret`")?;
    let access_token = cfg.access_token.as_deref().context("brak `access_token`")?;
    let account_id = cfg
        .ctid_trader_account_id
        .context("brak `ctid_trader_account_id`")?;

    info!("łączenie z {host}:{port}");
    let mut session = connect(host, port).await?;
    session.app_auth(client_id, client_secret).await?;
    info!("autoryzacja aplikacji OK");
    session.account_auth(access_token, account_id).await?;
    info!("autoryzacja konta {account_id} OK");

    // Mapowanie nazw symboli z configu na ID brokera.
    let all_symbols = session.symbols_list(account_id).await?;
    let by_name: HashMap<String, i64> = all_symbols
        .iter()
        .filter_map(|s| {
            s.symbol_name
                .clone()
                .map(|n| (n.to_uppercase(), s.symbol_id))
        })
        .collect();
    let mut id_to_name: HashMap<i64, String> = HashMap::new();
    let mut ids = Vec::new();
    for name in &cfg.symbols {
        match by_name.get(&name.to_uppercase()) {
            Some(&id) => {
                ids.push(id);
                id_to_name.insert(id, name.to_uppercase());
            }
            None => bail!("symbol {name} nie istnieje u tego brokera (sprawdź nazwę)"),
        }
    }
    info!("subskrybuję {} symboli: {:?}", ids.len(), cfg.symbols);
    session.subscribe_spots(account_id, ids).await?;

    let sender = session.sender();
    tokio::spawn(async move {
        let mut interval = tokio::time::interval(Duration::from_secs(10));
        loop {
            interval.tick().await;
            if sender.heartbeat().await.is_err() {
                break;
            }
        }
    });

    let mut sink = TickSink::new(&cfg.out_dir, cfg.flush_rows)?;
    let mut last_report = std::time::Instant::now();
    info!("nagrywanie rozpoczęte → {}", cfg.out_dir);

    loop {
        tokio::select! {
            ev = session.next_event() => {
                match ev {
                    Ok(Event::Spot(spot)) => {
                        let symbol_id = spot.symbol_id;
                        let name = id_to_name
                            .get(&symbol_id)
                            .cloned()
                            .unwrap_or_else(|| symbol_id.to_string());
                        sink.push(TickRow {
                            recv_ts_ms: now_ms(),
                            event_ts_ms: spot.timestamp,
                            symbol: name,
                            symbol_id,
                            bid_raw: spot.bid,
                            ask_raw: spot.ask,
                            bid_vol: None,
                            ask_vol: None,
                            seq: None,
                            src: "openapi",
                        })?;
                        if last_report.elapsed() > Duration::from_secs(60) {
                            info!("ticków zapisanych: {}", sink.rows_written);
                            last_report = std::time::Instant::now();
                        }
                    }
                    Ok(Event::Error(e)) => {
                        error!("błąd serwera {}: {:?}", e.error_code, e.description);
                    }
                    Ok(Event::Heartbeat) => {}
                    Ok(Event::ExecutionEvent(e)) => info!("execution event: {:?}", e.execution_type),
                    Ok(Event::OrderError(e)) => {
                        error!("order error {}: {:?}", e.error_code, e.description)
                    }
                    Ok(Event::Other(pt, _)) => warn!("nieobsługiwana ramka typu {pt}"),
                    Err(e) => {
                        error!("połączenie przerwane: {e}");
                        break;
                    }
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
