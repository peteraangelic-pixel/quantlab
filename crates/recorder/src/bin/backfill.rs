//! backfill — łata luki demo-feedu historycznymi trendbarami M1 z Open API
//! (ProtoOAGetTrendbarsReq). Zapis do parquet ODDZIELNIE od ticków
//! (data/bars_backfill/) — bary to nie ticki, nie udajemy schematu tick.
//!
//! Odczyt-only (zero zleceń); host tylko demo, ctid przez discovery listą
//! kont tokenu (ctid ≠ login FIX).
//!
//! Użycie:
//!   backfill <config.toml> <od> <do> [--out <katalog>] [--period M1|M5|M15]
//! gdzie <od>/<do> to UTC "YYYY-MM-DDTHH:MM" (do wyłącznie), np.
//!   backfill config/recorder.toml 2026-07-16T01:00 2026-07-16T15:00

use std::collections::BTreeMap;
use std::fs::File;
use std::path::PathBuf;
use std::sync::Arc;

use anyhow::{bail, ensure, Context, Result};
use arrow::array::{Float64Builder, Int64Builder, StringBuilder};
use arrow::datatypes::{DataType, Field, Schema};
use arrow::record_batch::RecordBatch;
use chrono::NaiveDateTime;
use ctrader::proto::*;
use parquet::arrow::ArrowWriter;
use parquet::basic::Compression;
use parquet::file::properties::WriterProperties;
use parquet::format::KeyValue;
use serde::Deserialize;
use tracing::{info, warn};

const PRICE_SCALE: f64 = 100_000.0;
/// Kawałek zapytania: 1440 barów — bezpiecznie poniżej limitów serwera
/// (dla M1 to 24 h; dla dłuższych okresów proporcjonalnie więcej czasu).
const CHUNK_BARS: i64 = 1440;

#[derive(Debug, Deserialize)]
struct Cfg {
    host: Option<String>,
    port: Option<u16>,
    client_id: Option<String>,
    client_secret: Option<String>,
    access_token: Option<String>,
    ctid_trader_account_id: Option<i64>,
    symbols: Vec<String>,
}

#[derive(Debug, Clone, PartialEq)]
struct Bar {
    ts_ms: i64,
    open: f64,
    high: f64,
    low: f64,
    close: f64,
    tick_volume: i64,
}

/// ProtoOATrendbar → OHLC w cenach (low + delty, skala 1e-5).
fn to_bar(tb: &ProtoOaTrendbar) -> Option<Bar> {
    let ts_ms = tb.utc_timestamp_in_minutes? as i64 * 60_000;
    let low_raw = tb.low? as f64;
    let low = low_raw / PRICE_SCALE;
    let open = (low_raw + tb.delta_open? as f64) / PRICE_SCALE;
    let close = (low_raw + tb.delta_close? as f64) / PRICE_SCALE;
    let high = (low_raw + tb.delta_high? as f64) / PRICE_SCALE;
    Some(Bar {
        ts_ms,
        open,
        high,
        low,
        close,
        tick_volume: tb.volume,
    })
}

fn parse_utc(s: &str) -> Result<i64> {
    let dt = NaiveDateTime::parse_from_str(s, "%Y-%m-%dT%H:%M")
        .with_context(|| format!("zły format czasu: {s} (oczekuję YYYY-MM-DDTHH:MM UTC)"))?;
    Ok(dt.and_utc().timestamp_millis())
}

fn write_parquet(
    out_dir: &str,
    period_name: &str,
    from_ms: i64,
    to_ms: i64,
    rows: &BTreeMap<(String, i64), (i64, Bar)>,
) -> Result<PathBuf> {
    let schema = Arc::new(Schema::new(vec![
        Field::new("ts_ms", DataType::Int64, false),
        Field::new("symbol", DataType::Utf8, false),
        Field::new("symbol_id", DataType::Int64, false),
        Field::new("open", DataType::Float64, false),
        Field::new("high", DataType::Float64, false),
        Field::new("low", DataType::Float64, false),
        Field::new("close", DataType::Float64, false),
        Field::new("tick_volume", DataType::Int64, false),
    ]));
    let mut ts = Int64Builder::new();
    let mut symbol = StringBuilder::new();
    let mut symbol_id = Int64Builder::new();
    let mut open = Float64Builder::new();
    let mut high = Float64Builder::new();
    let mut low = Float64Builder::new();
    let mut close = Float64Builder::new();
    let mut vol = Int64Builder::new();
    for ((sym, _), (sid, b)) in rows {
        ts.append_value(b.ts_ms);
        symbol.append_value(sym);
        symbol_id.append_value(*sid);
        open.append_value(b.open);
        high.append_value(b.high);
        low.append_value(b.low);
        close.append_value(b.close);
        vol.append_value(b.tick_volume);
    }
    let batch = RecordBatch::try_new(
        schema.clone(),
        vec![
            Arc::new(ts.finish()),
            Arc::new(symbol.finish()),
            Arc::new(symbol_id.finish()),
            Arc::new(open.finish()),
            Arc::new(high.finish()),
            Arc::new(low.finish()),
            Arc::new(close.finish()),
            Arc::new(vol.finish()),
        ],
    )?;

    std::fs::create_dir_all(out_dir)?;
    let name = format!(
        "bars-{}-{}-{}.parquet",
        period_name.to_lowercase(),
        chrono::DateTime::from_timestamp_millis(from_ms)
            .unwrap()
            .format("%Y%m%d%H%M"),
        chrono::DateTime::from_timestamp_millis(to_ms)
            .unwrap()
            .format("%Y%m%d%H%M"),
    );
    let path = PathBuf::from(out_dir).join(name);
    let props = WriterProperties::builder()
        .set_compression(Compression::SNAPPY)
        .set_key_value_metadata(Some(vec![
            KeyValue::new("tool".to_string(), "backfill".to_string()),
            KeyValue::new("git_commit".to_string(), env!("GIT_HASH").to_string()),
            KeyValue::new("period".to_string(), period_name.to_string()),
            KeyValue::new("src".to_string(), "openapi_trendbars".to_string()),
        ]))
        .build();
    let mut writer = ArrowWriter::try_new(File::create(&path)?, schema, Some(props))?;
    writer.write(&batch)?;
    writer.close()?;
    Ok(path)
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt().with_env_filter("info").init();
    let mut args: Vec<String> = std::env::args().skip(1).collect();
    let mut out_dir = "data/bars_backfill".to_string();
    if let Some(i) = args.iter().position(|a| a == "--out") {
        ensure!(i + 1 < args.len(), "--out wymaga katalogu");
        out_dir = args.remove(i + 1);
        args.remove(i);
    }
    let mut period_name = "M1".to_string();
    if let Some(i) = args.iter().position(|a| a == "--period") {
        ensure!(i + 1 < args.len(), "--period wymaga wartości M1|M5|M15");
        period_name = args.remove(i + 1).to_uppercase();
        args.remove(i);
    }
    let (period, period_min) = match period_name.as_str() {
        "M1" => (ProtoOaTrendbarPeriod::M1, 1i64),
        "M5" => (ProtoOaTrendbarPeriod::M5, 5),
        "M15" => (ProtoOaTrendbarPeriod::M15, 15),
        other => bail!("nieobsługiwany okres: {other} (M1|M5|M15)"),
    };
    let chunk_ms = CHUNK_BARS * period_min * 60_000;
    if args.len() != 3 {
        eprintln!("użycie: backfill <config.toml> <od: YYYY-MM-DDTHH:MM> <do> [--out dir] [--period M1|M5|M15]");
        std::process::exit(2);
    }
    let cfg: Cfg =
        toml::from_str(&std::fs::read_to_string(&args[0])?).context("parsowanie configu")?;
    let from_ms = parse_utc(&args[1])?;
    let to_ms = parse_utc(&args[2])?;
    ensure!(from_ms < to_ms, "zakres pusty: od >= do");

    let host = cfg.host.as_deref().context("brak `host`")?;
    ensure!(
        host == "demo.ctraderapi.com",
        "ODMOWA: backfill tylko z hosta demo (jest: {host})"
    );
    let port = cfg.port.context("brak `port`")?;
    let access_token = cfg.access_token.as_deref().context("brak `access_token`")?;
    let cfg_id = cfg
        .ctid_trader_account_id
        .context("brak `ctid_trader_account_id`")?;

    let mut s = ctrader::connect(host, port).await?;
    s.app_auth(
        cfg.client_id.as_deref().context("brak `client_id`")?,
        cfg.client_secret
            .as_deref()
            .context("brak `client_secret`")?,
    )
    .await?;
    let accounts = s.account_list(access_token).await?;
    let ctid = accounts
        .iter()
        .find(|a| {
            (a.trader_login == Some(cfg_id) || a.ctid_trader_account_id as i64 == cfg_id)
                && a.is_live != Some(true)
        })
        .map(|a| a.ctid_trader_account_id as i64)
        .with_context(|| format!("token nie obejmuje konta demo o id/loginie {cfg_id}"))?;
    s.account_auth(access_token, ctid).await?;
    info!("zalogowano: ctid {ctid} (demo)");

    let all = s.symbols_list(ctid).await?;
    // (symbol, id) w kolejności z configu; brakujące symbole = twardy błąd.
    let mut wanted: Vec<(String, i64)> = Vec::new();
    for name in &cfg.symbols {
        let id = all
            .iter()
            .find(|x| x.symbol_name.as_deref() == Some(name.as_str()))
            .map(|x| x.symbol_id)
            .with_context(|| format!("symbol {name} nieznany u brokera"))?;
        wanted.push((name.clone(), id));
    }

    // Klucz (symbol, ts) deduplikuje nakładki między kawałkami zapytań.
    let mut rows: BTreeMap<(String, i64), (i64, Bar)> = BTreeMap::new();
    for (name, sid) in &wanted {
        let mut got = 0usize;
        let mut chunk_from = from_ms;
        while chunk_from < to_ms {
            let chunk_to = (chunk_from + chunk_ms).min(to_ms);
            // Serwer limituje tempo zapytań o historię (BLOCKED_PAYLOAD_TYPE
            // "rate limited") — stały odstęp + backoff wykładniczy na blokadę.
            tokio::time::sleep(std::time::Duration::from_millis(600)).await;
            let mut attempt = 0u32;
            let res = loop {
                match s
                    .get_trendbars(ctid, *sid, period, chunk_from, chunk_to)
                    .await
                {
                    Ok(r) => break r,
                    Err(e) if format!("{e:#}").contains("rate limited") && attempt < 6 => {
                        attempt += 1;
                        let wait = 2u64.pow(attempt);
                        warn!("{name}: rate limit — czekam {wait} s (próba {attempt}/6)");
                        tokio::time::sleep(std::time::Duration::from_secs(wait)).await;
                    }
                    Err(e) => {
                        return Err(e)
                            .with_context(|| format!("trendbary {name} {chunk_from}..{chunk_to}"))
                    }
                }
            };
            if res.has_more == Some(true) {
                bail!("serwer uciął odpowiedź dla {name} — zmniejsz CHUNK_BARS");
            }
            for tb in &res.trendbar {
                let Some(bar) = to_bar(tb) else {
                    warn!("{name}: bar bez kompletu pól — pomijam");
                    continue;
                };
                if bar.ts_ms >= from_ms && bar.ts_ms < to_ms {
                    got += 1;
                    rows.insert((name.clone(), bar.ts_ms), (*sid, bar));
                }
            }
            chunk_from = chunk_to;
        }
        info!("{name}: {got} barów {period_name}");
    }
    ensure!(
        !rows.is_empty(),
        "serwer nie zwrócił żadnych barów w zakresie"
    );

    let path = write_parquet(&out_dir, &period_name, from_ms, to_ms, &rows)?;
    println!(
        "zapisano {} barów ({} symboli) → {}",
        rows.len(),
        wanted.len(),
        path.display()
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn konwersja_trendbara_low_plus_delty() {
        let tb = ProtoOaTrendbar {
            volume: 123,
            period: None,
            low: Some(6_400_000_000),                   // 64000.00000
            delta_open: Some(50_000),                   // +0.5
            delta_close: Some(100_000),                 // +1.0
            delta_high: Some(200_000),                  // +2.0
            utc_timestamp_in_minutes: Some(29_738_700), // ms/60000
        };
        let b = to_bar(&tb).unwrap();
        assert_eq!(b.ts_ms, 29_738_700i64 * 60_000);
        assert!((b.low - 64_000.0).abs() < 1e-9);
        assert!((b.open - 64_000.5).abs() < 1e-9);
        assert!((b.close - 64_001.0).abs() < 1e-9);
        assert!((b.high - 64_002.0).abs() < 1e-9);
        assert_eq!(b.tick_volume, 123);
    }

    #[test]
    fn bar_bez_pol_daje_none() {
        let tb = ProtoOaTrendbar {
            volume: 1,
            period: None,
            low: None,
            delta_open: None,
            delta_close: None,
            delta_high: None,
            utc_timestamp_in_minutes: Some(1),
        };
        assert!(to_bar(&tb).is_none());
    }

    #[test]
    fn parsowanie_czasu_utc() {
        assert_eq!(parse_utc("1970-01-01T00:01").unwrap(), 60_000);
        assert!(parse_utc("2026-07-16").is_err());
    }
}
