mod config;
mod sink;

use std::collections::HashMap;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use anyhow::{bail, Result};
use ctrader::{connect, Event};
use tracing::{error, info, warn};

use config::Config;
use sink::{TickRow, TickSink};

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as i64
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "info".into()),
        )
        .init();

    let cfg_path = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "config/recorder.toml".to_string());
    let cfg = Config::load(&cfg_path)?;
    info!("łączenie z {}:{}", cfg.host, cfg.port);

    let mut session = connect(&cfg.host, cfg.port).await?;
    session.app_auth(&cfg.client_id, &cfg.client_secret).await?;
    info!("autoryzacja aplikacji OK");
    session
        .account_auth(&cfg.access_token, cfg.ctid_trader_account_id)
        .await?;
    info!("autoryzacja konta {} OK", cfg.ctid_trader_account_id);

    // Mapowanie nazw symboli z configu na ID brokera.
    let all_symbols = session.symbols_list(cfg.ctid_trader_account_id).await?;
    let by_name: HashMap<String, i64> = all_symbols
        .iter()
        .filter_map(|s| s.symbol_name.clone().map(|n| (n.to_uppercase(), s.symbol_id)))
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
    session
        .subscribe_spots(cfg.ctid_trader_account_id, ids)
        .await?;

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
