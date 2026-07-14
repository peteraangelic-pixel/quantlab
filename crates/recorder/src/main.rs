mod config;
mod fix_source;
mod openapi_source;
mod sink;

use anyhow::{bail, Result};
use std::time::{SystemTime, UNIX_EPOCH};
use tracing::info;

use config::Config;

pub(crate) fn now_ms() -> i64 {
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
    info!(
        "recorder v{} ({}), źródło: {}",
        env!("CARGO_PKG_VERSION"),
        env!("GIT_HASH"),
        cfg.source
    );

    match cfg.source.as_str() {
        "fix" => fix_source::run(cfg).await,
        "openapi" => openapi_source::run(cfg).await,
        other => bail!("nieznane źródło danych: {other} (dozwolone: fix, openapi)"),
    }
}
