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
use tracing::info;

/// Ceny spot w Open API są przesyłane jako uint64 * 100000.
pub const PRICE_SCALE: f64 = 100_000.0;

pub struct TickRow {
    pub recv_ts_ms: i64,
    pub event_ts_ms: Option<i64>,
    pub symbol: String,
    pub symbol_id: i64,
    pub bid_raw: Option<u64>,
    pub ask_raw: Option<u64>,
}

/// Zapis ticków do plików parquet rotowanych co godzinę:
/// `<out_dir>/ticks-YYYYMMDD-HH.parquet`.
pub struct TickSink {
    out_dir: PathBuf,
    schema: Arc<Schema>,
    flush_rows: usize,
    buffer: Vec<TickRow>,
    writer: Option<(ArrowWriter<File>, String)>,
    pub rows_written: u64,
}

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
        ]));
        Ok(Self {
            out_dir,
            schema,
            flush_rows,
            buffer: Vec::new(),
            writer: None,
            rows_written: 0,
        })
    }

    fn hour_key(ts_ms: i64) -> String {
        let dt: DateTime<Utc> = DateTime::from_timestamp_millis(ts_ms).unwrap_or_default();
        dt.format("%Y%m%d-%H").to_string()
    }

    pub fn push(&mut self, row: TickRow) -> Result<()> {
        self.buffer.push(row);
        if self.buffer.len() >= self.flush_rows {
            self.flush()?;
        }
        Ok(())
    }

    pub fn flush(&mut self) -> Result<()> {
        if self.buffer.is_empty() {
            return Ok(());
        }
        let key = Self::hour_key(self.buffer[0].recv_ts_ms);
        let rotate = match &self.writer {
            Some((_, current)) => *current != key,
            None => true,
        };
        if rotate {
            self.close_writer()?;
            let path = self.out_dir.join(format!("ticks-{key}.parquet"));
            info!("otwieram nowy plik: {}", path.display());
            let file = File::create(&path)?;
            let props = WriterProperties::builder()
                .set_compression(Compression::SNAPPY)
                .build();
            let writer = ArrowWriter::try_new(file, self.schema.clone(), Some(props))?;
            self.writer = Some((writer, key));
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
        for r in self.buffer.drain(..) {
            recv_ts.append_value(r.recv_ts_ms);
            event_ts.append_option(r.event_ts_ms);
            symbol.append_value(&r.symbol);
            symbol_id.append_value(r.symbol_id);
            bid_raw.append_option(r.bid_raw);
            ask_raw.append_option(r.ask_raw);
            bid.append_option(r.bid_raw.map(|v| v as f64 / PRICE_SCALE));
            ask.append_option(r.ask_raw.map(|v| v as f64 / PRICE_SCALE));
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
            ],
        )?;
        if let Some((writer, _)) = &mut self.writer {
            writer.write(&batch)?;
            writer.flush()?;
        }
        self.rows_written += n as u64;
        Ok(())
    }

    fn close_writer(&mut self) -> Result<()> {
        if let Some((writer, key)) = self.writer.take() {
            writer.close()?;
            info!("zamknięto plik godziny {key}");
        }
        Ok(())
    }

    pub fn close(mut self) -> Result<u64> {
        self.flush()?;
        self.close_writer()?;
        Ok(self.rows_written)
    }
}
