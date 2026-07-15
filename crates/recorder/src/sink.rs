use std::fs::File;
use std::path::PathBuf;
use std::sync::Arc;

use anyhow::Result;
use arrow::array::{Float64Builder, Int64Builder, StringBuilder, UInt64Builder};
use arrow::datatypes::{DataType, Field, Schema};
use arrow::record_batch::RecordBatch;
use chrono::{DateTime, Utc};
use parquet::arrow::ArrowWriter;
use parquet::basic::Compression;
use parquet::file::properties::WriterProperties;
use parquet::format::KeyValue;
use tracing::info;

/// Ceny spot w Open API są przesyłane jako uint64 * 100000; ceny z FIX
/// (dziesiętne stringi) normalizujemy do tej samej skali.
pub const PRICE_SCALE: f64 = 100_000.0;

pub struct TickRow {
    pub recv_ts_ms: i64,
    /// Znacznik czasu brokera (Open API: spot timestamp; FIX: SendingTime).
    pub event_ts_ms: Option<i64>,
    pub symbol: String,
    pub symbol_id: i64,
    pub bid_raw: Option<u64>,
    pub ask_raw: Option<u64>,
    /// Wolumeny top-of-book, jeśli źródło je podaje (FIX: tag 271).
    pub bid_vol: Option<f64>,
    pub ask_vol: Option<f64>,
    /// Numer sekwencyjny wiadomości źródła (FIX: tag 34).
    pub seq: Option<u64>,
    /// "fix" | "openapi"
    pub src: &'static str,
}

/// Zapis ticków do plików parquet rotowanych co godzinę:
/// `<out_dir>/ticks-YYYYMMDD-HH.parquet`. Metadane pliku niosą wersję
/// recordera i commit — żeby każdy plik dało się zawsze przypisać do kodu,
/// który go wytworzył.
pub struct TickSink {
    out_dir: PathBuf,
    schema: Arc<Schema>,
    flush_rows: usize,
    buffer: Vec<TickRow>,
    /// (writer, klucz godziny, ścieżka .partial)
    writer: Option<(ArrowWriter<File>, String, PathBuf)>,
    /// Unikalny sufiks nazw plików tej sesji — restart w obrębie tej samej
    /// godziny NIE nadpisze pliku poprzedniego procesu.
    session_id: u64,
    last_flush: std::time::Instant,
    pub rows_written: u64,
}

/// Maksymalny czas przetrzymywania ticków w pamięci — nawet przy małym
/// ruchu dane trafiają na dysk co najwyżej po tym czasie.
const MAX_BUFFER_AGE: std::time::Duration = std::time::Duration::from_secs(30);

impl TickSink {
    pub fn new(out_dir: &str, flush_rows: usize) -> Result<Self> {
        let out_dir = PathBuf::from(out_dir);
        std::fs::create_dir_all(&out_dir)?;
        let schema = Arc::new(Schema::new(vec![
            Field::new("recv_ts_ms", DataType::Int64, false),
            Field::new("event_ts_ms", DataType::Int64, true),
            Field::new("symbol", DataType::Utf8, false),
            Field::new("symbol_id", DataType::Int64, false),
            Field::new("bid_raw", DataType::UInt64, true),
            Field::new("ask_raw", DataType::UInt64, true),
            Field::new("bid", DataType::Float64, true),
            Field::new("ask", DataType::Float64, true),
            Field::new("bid_vol", DataType::Float64, true),
            Field::new("ask_vol", DataType::Float64, true),
            Field::new("seq", DataType::UInt64, true),
            Field::new("src", DataType::Utf8, false),
        ]));
        Ok(Self {
            out_dir,
            schema,
            flush_rows,
            buffer: Vec::new(),
            writer: None,
            session_id: std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs(),
            last_flush: std::time::Instant::now(),
            rows_written: 0,
        })
    }

    fn hour_key(ts_ms: i64) -> String {
        let dt: DateTime<Utc> = DateTime::from_timestamp_millis(ts_ms).unwrap_or_default();
        dt.format("%Y%m%d-%H").to_string()
    }

    pub fn push(&mut self, row: TickRow) -> Result<()> {
        self.buffer.push(row);
        if self.buffer.len() >= self.flush_rows || self.last_flush.elapsed() >= MAX_BUFFER_AGE {
            self.flush()?;
        }
        Ok(())
    }

    pub fn flush(&mut self) -> Result<()> {
        self.last_flush = std::time::Instant::now();
        if self.buffer.is_empty() {
            return Ok(());
        }
        let key = Self::hour_key(self.buffer[0].recv_ts_ms);
        let rotate = match &self.writer {
            Some((_, current, _)) => *current != key,
            None => true,
        };
        if rotate {
            self.close_writer()?;
            // .partial do czasu zamknięcia — czytniki (glob *.parquet)
            // widzą wyłącznie kompletne pliki z poprawnym footerem.
            let path = self
                .out_dir
                .join(format!("ticks-{key}-{}.parquet.partial", self.session_id));
            info!("otwieram nowy plik: {}", path.display());
            let file = File::create(&path)?;
            let props = WriterProperties::builder()
                .set_compression(Compression::SNAPPY)
                .set_key_value_metadata(Some(vec![
                    KeyValue::new(
                        "recorder_version".to_string(),
                        env!("CARGO_PKG_VERSION").to_string(),
                    ),
                    KeyValue::new("git_commit".to_string(), env!("GIT_HASH").to_string()),
                ]))
                .build();
            let writer = ArrowWriter::try_new(file, self.schema.clone(), Some(props))?;
            self.writer = Some((writer, key, path));
        }

        let n = self.buffer.len();
        let mut recv_ts = Int64Builder::with_capacity(n);
        let mut event_ts = Int64Builder::with_capacity(n);
        let mut symbol = StringBuilder::new();
        let mut symbol_id = Int64Builder::with_capacity(n);
        let mut bid_raw = UInt64Builder::with_capacity(n);
        let mut ask_raw = UInt64Builder::with_capacity(n);
        let mut bid = Float64Builder::with_capacity(n);
        let mut ask = Float64Builder::with_capacity(n);
        let mut bid_vol = Float64Builder::with_capacity(n);
        let mut ask_vol = Float64Builder::with_capacity(n);
        let mut seq = UInt64Builder::with_capacity(n);
        let mut src = StringBuilder::new();
        for r in self.buffer.drain(..) {
            recv_ts.append_value(r.recv_ts_ms);
            event_ts.append_option(r.event_ts_ms);
            symbol.append_value(&r.symbol);
            symbol_id.append_value(r.symbol_id);
            bid_raw.append_option(r.bid_raw);
            ask_raw.append_option(r.ask_raw);
            bid.append_option(r.bid_raw.map(|v| v as f64 / PRICE_SCALE));
            ask.append_option(r.ask_raw.map(|v| v as f64 / PRICE_SCALE));
            bid_vol.append_option(r.bid_vol);
            ask_vol.append_option(r.ask_vol);
            seq.append_option(r.seq);
            src.append_value(r.src);
        }
        let batch = RecordBatch::try_new(
            self.schema.clone(),
            vec![
                Arc::new(recv_ts.finish()),
                Arc::new(event_ts.finish()),
                Arc::new(symbol.finish()),
                Arc::new(symbol_id.finish()),
                Arc::new(bid_raw.finish()),
                Arc::new(ask_raw.finish()),
                Arc::new(bid.finish()),
                Arc::new(ask.finish()),
                Arc::new(bid_vol.finish()),
                Arc::new(ask_vol.finish()),
                Arc::new(seq.finish()),
                Arc::new(src.finish()),
            ],
        )?;
        if let Some((writer, _, _)) = &mut self.writer {
            writer.write(&batch)?;
            writer.flush()?;
        }
        self.rows_written += n as u64;
        Ok(())
    }

    fn close_writer(&mut self) -> Result<()> {
        if let Some((writer, key, path)) = self.writer.take() {
            writer.close()?;
            let final_path = path.with_extension(""); // zdejmuje ".partial"
            std::fs::rename(&path, &final_path)?;
            info!("zamknięto plik godziny {key}: {}", final_path.display());
        }
        Ok(())
    }

    pub fn close(mut self) -> Result<u64> {
        self.flush()?;
        self.close_writer()?;
        Ok(self.rows_written)
    }
}
