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

/// Otwarty plik części: writer + kontekst potrzebny do rotacji i domknięcia.
struct OpenPart {
    writer: ArrowWriter<File>,
    /// Klucz godziny UTC ("YYYYMMDD-HH") — wszystkie wiersze w pliku są z niej.
    hour_key: String,
    /// Ścieżka `.partial` (bez footera); przy domknięciu tracimy ten sufiks.
    path: PathBuf,
    opened_at: std::time::Instant,
}

/// Zapis ticków do plików parquet:
/// `<out_dir>/ticks-YYYYMMDD-HH-<sesja>-<część>.parquet`.
///
/// Plik jest domykany (footer + zdjęcie sufiksu `.partial`) przy zmianie
/// godziny UTC **oraz** co [`PART_MAX_AGE`] — bo footer powstaje dopiero przy
/// `close()`, więc plik ubity w locie jest bezużyteczny. Zabicie procesu bez
/// sygnału (Harmonogram zadań Windows, `Stop-Process -Force`, pad zasilania)
/// kosztuje więc najwyżej jedną część, nie całą godzinę. Osierocone `.partial`
/// z poprzednich sesji są przy starcie odsuwane na bok (`.orphan`), żeby nie
/// udawały danych i były policzalne w sanity.
///
/// Metadane pliku niosą wersję recordera i commit — żeby każdy plik dało się
/// zawsze przypisać do kodu, który go wytworzył.
pub struct TickSink {
    out_dir: PathBuf,
    schema: Arc<Schema>,
    flush_rows: usize,
    buffer: Vec<TickRow>,
    part: Option<OpenPart>,
    /// Unikalny sufiks nazw plików tej sesji — restart w obrębie tej samej
    /// godziny NIE nadpisze pliku poprzedniego procesu.
    session_id: u64,
    /// Licznik części w obrębie sesji (rośnie monotonicznie).
    part_seq: u32,
    last_flush: std::time::Instant,
    pub rows_written: u64,
}

/// Maksymalny czas przetrzymywania ticków w pamięci — nawet przy małym
/// ruchu dane trafiają na dysk co najwyżej po tym czasie.
const MAX_BUFFER_AGE: std::time::Duration = std::time::Duration::from_secs(30);

/// Maksymalny czas życia JEDNEJ części pliku = górna granica danych traconych
/// przy zabiciu procesu bez sygnału. 5 min ≈ 2–3 tys. ticków przy typowym
/// ruchu; więcej plików na godzinę to koszt, którego czytniki nie odczuwają
/// (i tak globują `ticks-*.parquet`).
const PART_MAX_AGE: std::time::Duration = std::time::Duration::from_secs(300);

impl TickSink {
    pub fn new(out_dir: &str, flush_rows: usize) -> Result<Self> {
        let out_dir = PathBuf::from(out_dir);
        std::fs::create_dir_all(&out_dir)?;
        sweep_orphan_partials(&out_dir);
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
            part: None,
            session_id: std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs(),
            part_seq: 0,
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
        // Bufor bywa okrakiem na granicy godziny — każdy kawałek idzie do
        // pliku SWOJEJ godziny (wcześniej cała porcja lądowała w godzinie
        // pierwszego wiersza, więc pliki przeciekały u sąsiada).
        let rows: Vec<TickRow> = self.buffer.drain(..).collect();
        let mut chunk: Vec<TickRow> = Vec::new();
        let mut chunk_key: Option<String> = None;
        for row in rows {
            let key = Self::hour_key(row.recv_ts_ms);
            match &chunk_key {
                Some(k) if *k == key => {}
                Some(_) => {
                    let key_done = chunk_key.take().expect("klucz ustawiony");
                    self.write_chunk(&key_done, std::mem::take(&mut chunk))?;
                }
                None => {}
            }
            chunk_key = Some(key);
            chunk.push(row);
        }
        if let Some(key) = chunk_key {
            self.write_chunk(&key, chunk)?;
        }
        Ok(())
    }

    /// Zapisuje porcję wierszy Z JEDNEJ godziny, otwierając w razie potrzeby
    /// nową część pliku (zmiana godziny albo wiek części > [`PART_MAX_AGE`]).
    fn write_chunk(&mut self, key: &str, rows: Vec<TickRow>) -> Result<()> {
        if rows.is_empty() {
            return Ok(());
        }
        let rotate = match &self.part {
            Some(p) => p.hour_key != key || p.opened_at.elapsed() >= PART_MAX_AGE,
            None => true,
        };
        if rotate {
            self.close_part()?;
            self.part_seq += 1;
            // .partial do czasu zamknięcia — czytniki (glob *.parquet)
            // widzą wyłącznie kompletne pliki z poprawnym footerem.
            let path = self.out_dir.join(format!(
                "ticks-{key}-{}-{:04}.parquet.partial",
                self.session_id, self.part_seq
            ));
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
            let writer = ArrowWriter::try_new(file.try_clone()?, self.schema.clone(), Some(props))?;
            self.part = Some(OpenPart {
                writer,
                hour_key: key.to_string(),
                path,
                opened_at: std::time::Instant::now(),
            });
        }

        let n = rows.len();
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
        for r in rows {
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
        match &mut self.part {
            Some(p) => {
                p.writer.write(&batch)?;
                p.writer.flush()?;
            }
            // Nie może się zdarzyć (rotacja wyżej zawsze otwiera plik), ale
            // cicha utrata ticków byłaby gorsza niż głośny błąd.
            None => anyhow::bail!("brak otwartego pliku przy zapisie {n} ticków"),
        }
        self.rows_written += n as u64;
        Ok(())
    }

    fn close_part(&mut self) -> Result<()> {
        if let Some(p) = self.part.take() {
            let OpenPart {
                writer,
                hour_key,
                path,
                ..
            } = p;
            writer.close()?;
            let final_path = path.with_extension(""); // zdejmuje ".partial"
            std::fs::rename(&path, &final_path)?;
            info!(
                "zamknięto część godziny {hour_key}: {}",
                final_path.display()
            );
        }
        Ok(())
    }

    pub fn close(mut self) -> Result<u64> {
        self.flush()?;
        self.close_part()?;
        Ok(self.rows_written)
    }
}

/// Osierocone `.partial` (proces ubity bez sygnału — plik bez footera, więc
/// nieczytelny) odsuwamy na bok z sufiksem `.orphan`. Nie kasujemy: to dowód
/// ile danych przepadło i kiedy, a sanity ma je zgłaszać. Błąd zmiany nazwy
/// nie może zatrzymać startu recordera — nagrywanie jest ważniejsze.
fn sweep_orphan_partials(out_dir: &std::path::Path) {
    let Ok(entries) = std::fs::read_dir(out_dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|e| e.to_str()) != Some("partial") {
            continue;
        }
        let target = path.with_extension("partial.orphan");
        match std::fs::rename(&path, &target) {
            Ok(()) => tracing::warn!(
                "osierocony plik z poprzedniej sesji (dane utracone, brak footera): {}",
                target.display()
            ),
            Err(e) => tracing::warn!("nie mogę odsunąć {}: {e}", path.display()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(ts_ms: i64) -> TickRow {
        TickRow {
            recv_ts_ms: ts_ms,
            event_ts_ms: Some(ts_ms),
            symbol: "XAUUSD".into(),
            symbol_id: 41,
            bid_raw: Some(330_000_000),
            ask_raw: Some(330_003_000),
            bid_vol: None,
            ask_vol: None,
            seq: None,
            src: "fix",
        }
    }

    /// Epoka ms dla podanej godziny UTC 2026-07-25 (klucz "20260725-HH").
    fn hour_ms(hour: i64, extra_ms: i64) -> i64 {
        // 2026-07-25T00:00:00Z
        let day = DateTime::parse_from_rfc3339("2026-07-25T00:00:00Z")
            .unwrap()
            .timestamp_millis();
        day + hour * 3_600_000 + extra_ms
    }

    fn files(dir: &std::path::Path, suffix: &str) -> Vec<String> {
        let mut v: Vec<String> = std::fs::read_dir(dir)
            .unwrap()
            .flatten()
            .map(|e| e.file_name().to_string_lossy().to_string())
            .filter(|n| n.ends_with(suffix))
            .collect();
        v.sort();
        v
    }

    #[test]
    fn bufor_okrakiem_na_granicy_godziny_trafia_do_dwoch_plikow() {
        let dir = tempfile::tempdir().unwrap();
        let mut sink = TickSink::new(dir.path().to_str().unwrap(), 10_000).unwrap();
        // Jeden bufor: 3 ticki z godziny 14 i 2 z godziny 15.
        for ms in [0, 1_000, 3_599_000] {
            sink.push(row(hour_ms(14, ms))).unwrap();
        }
        for ms in [10, 2_000] {
            sink.push(row(hour_ms(15, ms))).unwrap();
        }
        let rows = sink.close().unwrap();
        assert_eq!(rows, 5);

        let names = files(dir.path(), ".parquet");
        assert_eq!(
            names.len(),
            2,
            "oczekuję po pliku na godzinę, mam {names:?}"
        );
        assert!(names[0].starts_with("ticks-20260725-14-"), "{names:?}");
        assert!(names[1].starts_with("ticks-20260725-15-"), "{names:?}");

        // Każdy plik zawiera WYŁĄCZNIE ticki swojej godziny.
        for (name, hour) in [(&names[0], 14i64), (&names[1], 15)] {
            let f = File::open(dir.path().join(name)).unwrap();
            let reader = parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder::try_new(f)
                .unwrap()
                .build()
                .unwrap();
            for batch in reader {
                let batch = batch.unwrap();
                let col = batch
                    .column(0)
                    .as_any()
                    .downcast_ref::<arrow::array::Int64Array>()
                    .unwrap();
                for i in 0..col.len() {
                    let h = (col.value(i) / 3_600_000) % 24;
                    assert_eq!(h, hour, "tick z godziny {h} w pliku godziny {hour}");
                }
            }
        }
    }

    #[test]
    fn zamkniete_czesci_nie_zostawiaja_partial() {
        let dir = tempfile::tempdir().unwrap();
        let mut sink = TickSink::new(dir.path().to_str().unwrap(), 2).unwrap();
        for i in 0..6 {
            sink.push(row(hour_ms(9, i * 100))).unwrap();
        }
        sink.close().unwrap();
        assert!(
            files(dir.path(), ".partial").is_empty(),
            "po close() nie może zostać żaden .partial"
        );
        assert_eq!(files(dir.path(), ".parquet").len(), 1);
    }

    #[test]
    fn osierocone_partial_odsuwane_przy_starcie() {
        let dir = tempfile::tempdir().unwrap();
        let orphan = dir
            .path()
            .join("ticks-20260724-13-1784803499-0007.parquet.partial");
        std::fs::write(&orphan, b"PAR1-bez-footera").unwrap();

        let sink = TickSink::new(dir.path().to_str().unwrap(), 100).unwrap();
        drop(sink);

        assert!(
            !orphan.exists(),
            "osierocony .partial powinien zniknąć z drogi"
        );
        let orphans = files(dir.path(), ".orphan");
        assert_eq!(orphans.len(), 1, "mam {orphans:?}");
        // Dane zostają na dysku — sweep nie kasuje dowodu straty.
        assert_eq!(
            std::fs::read(dir.path().join(&orphans[0])).unwrap(),
            b"PAR1-bez-footera"
        );
    }

    #[test]
    fn nazwa_pliku_niesie_sesje_i_numer_czesci() {
        let dir = tempfile::tempdir().unwrap();
        let mut sink = TickSink::new(dir.path().to_str().unwrap(), 1).unwrap();
        sink.push(row(hour_ms(3, 0))).unwrap();
        sink.close().unwrap();
        let names = files(dir.path(), ".parquet");
        let parts: Vec<&str> = names[0].trim_end_matches(".parquet").split('-').collect();
        // ticks-YYYYMMDD-HH-<sesja>-<czesc>
        assert_eq!(parts.len(), 5, "{names:?}");
        assert_eq!(parts[4], "0001", "pierwsza część sesji ma numer 0001");
    }
}
