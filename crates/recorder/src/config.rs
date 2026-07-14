use anyhow::{Context, Result};
use serde::Deserialize;

#[derive(Debug, Deserialize)]
pub struct Config {
    /// demo.ctraderapi.com lub live.ctraderapi.com
    pub host: String,
    pub port: u16,
    pub client_id: String,
    pub client_secret: String,
    pub access_token: String,
    pub ctid_trader_account_id: i64,
    /// Nazwy symboli tak, jak widnieją u brokera (np. "XAUUSD", "EURUSD").
    pub symbols: Vec<String>,
    pub out_dir: String,
    /// Co ile wierszy bufor trafia do pliku parquet.
    #[serde(default = "default_flush_rows")]
    pub flush_rows: usize,
}

fn default_flush_rows() -> usize {
    5000
}

impl Config {
    pub fn load(path: &str) -> Result<Self> {
        let raw = std::fs::read_to_string(path)
            .with_context(|| format!("nie mogę odczytać configu: {path}"))?;
        Ok(toml::from_str(&raw)?)
    }
}
