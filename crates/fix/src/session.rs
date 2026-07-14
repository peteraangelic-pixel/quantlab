use std::sync::Arc;

use anyhow::{Context, Result};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, ReadHalf};
use tokio::net::TcpStream;
use tokio::sync::mpsc;
use tokio_rustls::rustls::pki_types::ServerName;
use tokio_rustls::rustls::{ClientConfig, RootCertStore};
use tokio_rustls::TlsConnector;
use tracing::warn;

use crate::msg::{build, parse, RawMsg, SOH};

#[derive(Debug, Clone)]
pub struct FixConfig {
    pub host: String,
    pub port: u16,
    pub sender_comp_id: String,
    pub target_comp_id: String,
    /// "QUOTE" (dane) lub "TRADE" (zlecenia) — trafia w 50 i 57.
    pub sub_id: String,
    pub username: String,
    pub password: String,
    pub heartbeat_secs: u32,
}

pub trait Stream: AsyncRead + AsyncWrite + Send + Unpin {}
impl<T: AsyncRead + AsyncWrite + Send + Unpin> Stream for T {}

/// Klonowalny uchwyt wysyłki. Task piszący nadaje numery sekwencyjne (34),
/// więc kolejność wywołań == kolejność sekwencji.
#[derive(Clone)]
pub struct FixSender {
    tx: mpsc::Sender<(String, Vec<(u32, String)>)>,
}

impl FixSender {
    pub async fn send(&self, msg_type: &str, body: Vec<(u32, String)>) -> Result<()> {
        self.tx
            .send((msg_type.to_string(), body))
            .await
            .context("task piszący FIX zakończony")
    }

    pub async fn logon(&self, cfg: &FixConfig) -> Result<()> {
        self.send(
            "A",
            vec![
                (98, "0".into()),
                (108, cfg.heartbeat_secs.to_string()),
                (141, "Y".into()),
                (553, cfg.username.clone()),
                (554, cfg.password.clone()),
            ],
        )
        .await
    }

    pub async fn heartbeat(&self, test_req_id: Option<&str>) -> Result<()> {
        let mut body = Vec::new();
        if let Some(id) = test_req_id {
            body.push((112, id.to_string()));
        }
        self.send("0", body).await
    }

    /// SecurityListRequest — do zmapowania nazw symboli na numeryczne ID.
    pub async fn security_list(&self) -> Result<()> {
        self.send("x", vec![(320, "seclist-1".into()), (559, "0".into())])
            .await
    }

    /// Subskrypcja top-of-book (bid+ask) dla podanych ID symboli.
    pub async fn market_data_request(&self, req_id: &str, symbol_ids: &[i64]) -> Result<()> {
        let mut body = vec![
            (262, req_id.to_string()),
            (263, "1".into()), // snapshot + aktualizacje
            (264, "1".into()), // tylko top of book
            (265, "1".into()), // incremental refresh
            (267, "2".into()),
            (269, "0".into()), // bid
            (269, "1".into()), // offer
            (146, symbol_ids.len().to_string()),
        ];
        for id in symbol_ids {
            body.push((55, id.to_string()));
        }
        self.send("V", body).await
    }
}

pub struct FixReceiver {
    reader: ReadHalf<Box<dyn Stream>>,
    buf: Vec<u8>,
}

impl FixReceiver {
    pub async fn next(&mut self) -> Result<RawMsg> {
        loop {
            if let Some(msg) = self.try_extract() {
                return Ok(msg);
            }
            let mut chunk = [0u8; 16 * 1024];
            let n = self.reader.read(&mut chunk).await?;
            anyhow::ensure!(n > 0, "serwer FIX zamknął połączenie");
            self.buf.extend_from_slice(&chunk[..n]);
        }
    }

    /// Kompletna ramka kończy się polem "10=xxx<SOH>".
    fn try_extract(&mut self) -> Option<RawMsg> {
        let pat = b"\x0110=";
        let pos = self
            .buf
            .windows(pat.len())
            .position(|w| w == pat)?;
        let tail_start = pos + pat.len();
        let soh_off = self.buf[tail_start..].iter().position(|&b| b == SOH)?;
        let end = tail_start + soh_off + 1;
        let frame: Vec<u8> = self.buf.drain(..end).collect();
        Some(parse(&frame))
    }
}

/// Łączy się przez TLS i startuje task piszący (numeracja sekwencji od 1).
pub async fn connect(cfg: &FixConfig) -> Result<(FixSender, FixReceiver)> {
    let mut roots = RootCertStore::empty();
    roots.extend(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());
    let tls_config = ClientConfig::builder()
        .with_root_certificates(roots)
        .with_no_client_auth();
    let connector = TlsConnector::from(Arc::new(tls_config));

    let tcp = TcpStream::connect((cfg.host.as_str(), cfg.port))
        .await
        .with_context(|| format!("TCP connect {}:{}", cfg.host, cfg.port))?;
    tcp.set_nodelay(true)?;
    let server_name = ServerName::try_from(cfg.host.clone())?;
    let tls = connector
        .connect(server_name, tcp)
        .await
        .context("TLS handshake FIX")?;

    let boxed: Box<dyn Stream> = Box::new(tls);
    let (reader, mut writer) = tokio::io::split(boxed);

    let (tx, mut rx) = mpsc::channel::<(String, Vec<(u32, String)>)>(4096);
    let hdr = (
        cfg.sender_comp_id.clone(),
        cfg.target_comp_id.clone(),
        cfg.sub_id.clone(),
    );
    tokio::spawn(async move {
        let mut seq: u64 = 1;
        while let Some((msg_type, body)) = rx.recv().await {
            let frame = build(&msg_type, seq, &hdr.0, &hdr.1, &hdr.2, &hdr.2, &body);
            seq += 1;
            if let Err(e) = writer.write_all(&frame).await {
                warn!("task piszący FIX kończy pracę: {e}");
                break;
            }
            let _ = writer.flush().await;
        }
    });

    Ok((
        FixSender { tx },
        FixReceiver {
            reader,
            buf: Vec::with_capacity(64 * 1024),
        },
    ))
}
