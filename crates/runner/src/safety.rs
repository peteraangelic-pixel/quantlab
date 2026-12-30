//! Bezpieczniki i audyt — kontrakt dziedziczony z crates/trader:
//! audyt JSONL (intencja PRZED wysłaniem), stany niepewne blokują otwarcia,
//! kill-switch, limity globalne, sufity wolumenu per symbol.

use std::io::Write as _;
use std::path::PathBuf;

use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};

/// Loginy (trader_login) kont demo z prawem handlu przez runner.
/// Rozszerzenie = świadoma zmiana kodu, celowo nie config.
pub const ALLOWED_LOGINS: &[i64] = &[4249985];
/// Jedyny dozwolony host Open API (demo). Live wymaga zmiany kodu.
pub const ALLOWED_HOST: &str = "demo.ctraderapi.com";

pub fn check_host(host: &str) -> Result<()> {
    ensure!(
        host == ALLOWED_HOST,
        "ODMOWA: host {host} poza allowlistą demo ({ALLOWED_HOST})"
    );
    Ok(())
}

pub fn kill_switch_path() -> PathBuf {
    std::env::var("QL_KILL_SWITCH")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from("ops/KILL_SWITCH"))
}

pub fn ensure_no_kill_switch() -> Result<()> {
    let p = kill_switch_path();
    ensure!(
        !p.exists(),
        "KILL-SWITCH aktywny ({}) — otwarcia zablokowane (zamknięcia dozwolone)",
        p.display()
    );
    Ok(())
}

/// Sufity wolumenu POJEDYNCZEGO zlecenia w jednostkach bazowych — ta sama
/// tabela co w crates/trader (1 = 1 oz XAUUSD, zweryfikowane na żywo).
/// Symbol spoza listy = odmowa (nie znamy jego jednostek).
pub fn max_qty(symbol: &str) -> Option<f64> {
    Some(match symbol {
        "XAUUSD" => 20.0,
        "EURUSD" | "USDJPY" => 100_000.0,
        "US500" | "NAS100" => 20.0,
        "BTCUSD" | "BTCEUR" => 0.5,
        "ETHUSD" => 20.0,
        "BNBUSD" => 60.0,
        "SOLUSD" => 500.0,
        "XRPUSD" => 30_000.0,
        "XTIUSD" => 100.0,
        _ => return None,
    })
}

pub fn check_qty(symbol: &str, qty: f64) -> Result<()> {
    ensure!(qty > 0.0, "qty musi być dodatnie");
    let cap = max_qty(symbol)
        .with_context(|| format!("symbol {symbol} poza listą dozwolonych — odmowa"))?;
    ensure!(
        qty <= cap,
        "qty {qty} > twardy sufit {cap} dla {symbol} — odmowa"
    );
    Ok(())
}

/// Open API liczy wolumen w 0.01 jednostki bazowej (1 oz = 100).
pub fn volume_cents(qty_units: f64) -> Result<i64> {
    let v = (qty_units * 100.0).round() as i64;
    ensure!(v > 0, "wolumen {qty_units} zaokrągla się do zera");
    Ok(v)
}

/// Dziennik JSONL — jedyne źródło prawdy przy rekonsyliacji.
pub struct Audit {
    pub path: PathBuf,
}

impl Audit {
    pub fn open(path: &str) -> Result<Self> {
        let path = PathBuf::from(path);
        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir).context("tworzenie katalogu audytu")?;
        }
        Ok(Self { path })
    }

    pub fn append(&self, mut v: Value) -> Result<()> {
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

    pub fn read(&self) -> String {
        std::fs::read_to_string(&self.path).unwrap_or_default()
    }
}

/// Statusy terminalne w audycie runnera (warstwa Open API).
pub fn is_terminal(status: &str) -> bool {
    matches!(
        status,
        "filled" | "rejected" | "cancelled" | "expired" | "unknown"
    )
}

#[derive(Debug, Clone, PartialEq)]
pub struct UnresolvedIntent {
    pub cl_ord_id: String,
    pub ts_ms: i64,
}

/// Intencje bez terminalnego wyniku = stany niepewne (blokują otwarcia).
pub fn unresolved_intents(audit_text: &str) -> Vec<UnresolvedIntent> {
    let mut intents: Vec<UnresolvedIntent> = Vec::new();
    let mut resolved: Vec<String> = Vec::new();
    for line in audit_text.lines() {
        let Ok(v) = serde_json::from_str::<Value>(line) else {
            continue;
        };
        let cl = v["cl_ord_id"].as_str().unwrap_or_default().to_string();
        match v["event"].as_str() {
            Some("intent") => intents.push(UnresolvedIntent {
                cl_ord_id: cl,
                ts_ms: v["ts_ms"].as_i64().unwrap_or(0),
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

/// Liczba intencji danego dnia UTC ("YYYY-MM-DD") — limit dzienny.
pub fn intents_on_day(audit_text: &str, day: &str) -> usize {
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

pub fn today_utc() -> String {
    chrono::Utc::now().format("%Y-%m-%d").to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn host_tylko_demo() {
        assert!(check_host("demo.ctraderapi.com").is_ok());
        assert!(check_host("live.ctraderapi.com").is_err());
        assert!(check_host("demo.ctraderapi.com.evil.com").is_err());
    }

    #[test]
    fn sufity_wolumenu_jak_w_traderze() {
        assert!(check_qty("XAUUSD", 20.0).is_ok());
        assert!(check_qty("XAUUSD", 20.01).is_err());
        assert!(check_qty("XAUUSD", 0.0).is_err());
        assert!(
            check_qty("GBPJPY", 0.01).is_err(),
            "symbol spoza listy = odmowa"
        );
    }

    #[test]
    fn wolumen_open_api_to_setne_jednostki() {
        assert_eq!(volume_cents(1.0).unwrap(), 100);
        assert_eq!(volume_cents(0.5).unwrap(), 50);
        assert_eq!(volume_cents(20.0).unwrap(), 2000);
        assert!(
            volume_cents(0.001).is_err(),
            "zaokrąglenie do zera = odmowa"
        );
    }

    #[test]
    fn niepewne_intencje_bez_terminalnego_wyniku() {
        let audit = r#"{"event":"intent","cl_ord_id":"a","ts_ms":1}
{"event":"exec","cl_ord_id":"a","status":"accepted","ts_ms":2}
{"event":"outcome","cl_ord_id":"a","status":"filled","ts_ms":3}
{"event":"intent","cl_ord_id":"b","ts_ms":4}
{"event":"uncertain","cl_ord_id":"b","ts_ms":5}
{"event":"intent","cl_ord_id":"c","ts_ms":6}
{"event":"outcome","cl_ord_id":"c","status":"accepted","ts_ms":7}"#;
        let u = unresolved_intents(audit);
        let ids: Vec<_> = u.iter().map(|i| i.cl_ord_id.as_str()).collect();
        assert_eq!(ids, vec!["b", "c"]);
    }

    #[test]
    fn limit_dzienny_liczy_intencje_z_dnia_utc() {
        let audit = r#"{"event":"intent","cl_ord_id":"a","ts_ms":1784300400000}
{"event":"intent","cl_ord_id":"b","ts_ms":1784214000000}"#;
        assert_eq!(intents_on_day(audit, "2026-07-17"), 1);
        assert_eq!(intents_on_day(audit, "2026-07-16"), 1);
        assert_eq!(intents_on_day(audit, "2026-07-15"), 0);
    }
}
