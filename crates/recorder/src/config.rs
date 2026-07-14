use std::collections::HashMap;

use anyhow::{Context, Result};
use serde::Deserialize;

#[derive(Debug, Deserialize)]
pub struct Config {
    /// "fix" (działa od razu na hasło konta) lub "openapi" (wymaga
    /// zatwierdzonej aplikacji z openapi.ctrader.com).
    #[serde(default = "default_source")]
    pub source: String,

    // --- Open API (pola płaskie dla kompatybilności z wcześniejszym formatem) ---
    pub host: Option<String>,
    pub port: Option<u16>,
    pub client_id: Option<String>,
    pub client_secret: Option<String>,
    pub access_token: Option<String>,
    pub ctid_trader_account_id: Option<i64>,

    // --- FIX (sesja QUOTE) ---
    pub fix: Option<FixSection>,

    /// Nazwy symboli tak, jak widnieją u brokera (np. "XAUUSD").
    pub symbols: Vec<String>,
    pub out_dir: String,
    /// Co ile wierszy bufor trafia do pliku parquet.
    #[serde(default = "default_flush_rows")]
    pub flush_rows: usize,
}

#[derive(Debug, Deserialize)]
pub struct FixSection {
    pub host: String,
    #[serde(default = "default_fix_port")]
    pub port: u16,
    /// np. "demo.pepperstoneuk.4249985"
    pub sender_comp_id: String,
    #[serde(default = "default_target_comp")]
    pub target_comp_id: String,
    /// numer konta, np. "4249985"
    pub username: String,
    /// hasło do konta cTrader
    pub password: String,
    /// Ręczne mapowanie nazwa → ID symbolu, gdy SecurityList nie wystarczy.
    #[serde(default)]
    pub symbol_ids: HashMap<String, i64>,
}

fn default_source() -> String {
    "fix".into()
}
fn default_flush_rows() -> usize {
    5000
}
fn default_fix_port() -> u16 {
    5211 // QUOTE SSL
}
fn default_target_comp() -> String {
    "cServer".into()
}

impl Config {
    pub fn load(path: &str) -> Result<Self> {
        let raw = std::fs::read_to_string(path)
            .with_context(|| format!("nie mogę odczytać configu: {path}"))?;
        Ok(toml::from_str(&raw)?)
    }
}
