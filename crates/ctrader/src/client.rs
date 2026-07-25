use std::sync::Arc;

use anyhow::{bail, Context, Result};
use prost::Message;
use tokio::io::{AsyncRead, AsyncWrite, ReadHalf};
use tokio::net::TcpStream;
use tokio::sync::mpsc;
use tokio_rustls::rustls::pki_types::ServerName;
use tokio_rustls::rustls::{ClientConfig, RootCertStore};
use tokio_rustls::TlsConnector;
use tracing::{debug, warn};

use crate::codec::{read_frame, write_frame};
use crate::proto::*;

/// Uchwyt do wysyłania ramek — klonowalny, bezpieczny między taskami.
#[derive(Clone)]
pub struct FrameSender {
    tx: mpsc::Sender<ProtoMessage>,
}

impl FrameSender {
    pub async fn send<M: Message>(&self, payload_type: u32, msg: &M) -> Result<()> {
        let frame = ProtoMessage {
            payload_type,
            payload: Some(msg.encode_to_vec()),
            client_msg_id: None,
        };
        self.tx.send(frame).await.context("write task closed")?;
        Ok(())
    }

    pub async fn heartbeat(&self) -> Result<()> {
        self.send(
            ProtoPayloadType::HeartbeatEvent as u32,
            &ProtoHeartbeatEvent { payload_type: None },
        )
        .await
    }
}

/// Zdarzenia przychodzące istotne dla warstwy wyżej.
///
/// Warianty różnią się rozmiarem (spot jest mały, ExecutionEvent duży), ale
/// pudełkowanie ich tutaj oznaczałoby alokację na KAŻDY tick — a spotów lecą
/// dziesiątki tysięcy na godzinę. Rozmiar enuma płacimy raz, na stosie.
#[allow(clippy::large_enum_variant)]
#[derive(Debug)]
pub enum Event {
    Spot(ProtoOaSpotEvent),
    ExecutionEvent(ProtoOaExecutionEvent),
    /// Błąd żądania zleceniowego (ORDER_ERROR_EVENT) — nie zrywa sesji.
    OrderError(ProtoOaOrderErrorEvent),
    Error(ProtoOaErrorRes),
    Heartbeat,
    /// Nierozpoznany/nieobsługiwany typ ramki (payloadType).
    Other(u32, ProtoMessage),
}

fn classify(frame: ProtoMessage) -> Event {
    let pt = frame.payload_type;
    let payload = frame.payload.as_deref().unwrap_or_default();
    if pt == ProtoOaPayloadType::ProtoOaSpotEvent as u32 {
        match ProtoOaSpotEvent::decode(payload) {
            Ok(e) => Event::Spot(e),
            Err(e) => {
                warn!("bad spot event: {e}");
                Event::Other(pt, frame)
            }
        }
    } else if pt == ProtoOaPayloadType::ProtoOaExecutionEvent as u32 {
        match ProtoOaExecutionEvent::decode(payload) {
            Ok(e) => Event::ExecutionEvent(e),
            Err(_) => Event::Other(pt, frame),
        }
    } else if pt == ProtoOaPayloadType::ProtoOaOrderErrorEvent as u32 {
        match ProtoOaOrderErrorEvent::decode(payload) {
            Ok(e) => Event::OrderError(e),
            Err(_) => Event::Other(pt, frame),
        }
    } else if pt == ProtoOaPayloadType::ProtoOaErrorRes as u32 {
        match ProtoOaErrorRes::decode(payload) {
            Ok(e) => Event::Error(e),
            Err(_) => Event::Other(pt, frame),
        }
    } else if pt == ProtoPayloadType::HeartbeatEvent as u32 {
        Event::Heartbeat
    } else {
        Event::Other(pt, frame)
    }
}

/// Sesja: czytnik ramek + uchwyt zapisu. Autoryzacja i subskrypcje są
/// sekwencyjne (request/response), potem `next_event()` w pętli.
pub struct CTraderSession {
    reader: ReadHalf<Box<dyn Stream>>,
    sender: FrameSender,
}

pub trait Stream: AsyncRead + AsyncWrite + Send + Unpin {}
impl<T: AsyncRead + AsyncWrite + Send + Unpin> Stream for T {}

/// Łączy się przez TLS i uruchamia task piszący.
pub async fn connect(host: &str, port: u16) -> Result<CTraderSession> {
    let mut roots = RootCertStore::empty();
    roots.extend(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());
    let config = ClientConfig::builder()
        .with_root_certificates(roots)
        .with_no_client_auth();
    let connector = TlsConnector::from(Arc::new(config));

    let tcp = TcpStream::connect((host, port))
        .await
        .with_context(|| format!("TCP connect {host}:{port}"))?;
    tcp.set_nodelay(true)?;
    let server_name = ServerName::try_from(host.to_string())?;
    let tls = connector
        .connect(server_name, tcp)
        .await
        .context("TLS handshake")?;

    let boxed: Box<dyn Stream> = Box::new(tls);
    let (reader, mut writer) = tokio::io::split(boxed);

    let (tx, mut rx) = mpsc::channel::<ProtoMessage>(4096);
    tokio::spawn(async move {
        while let Some(frame) = rx.recv().await {
            if let Err(e) = write_frame(&mut writer, &frame).await {
                warn!("write task terminating: {e}");
                break;
            }
        }
    });

    Ok(CTraderSession {
        reader,
        sender: FrameSender { tx },
    })
}

impl CTraderSession {
    pub fn sender(&self) -> FrameSender {
        self.sender.clone()
    }

    pub async fn next_event(&mut self) -> Result<Event> {
        let frame = read_frame(&mut self.reader).await?;
        Ok(classify(frame))
    }

    /// Wysyła żądanie i czeka na ramkę o typie `expected`, pomijając
    /// (z logiem) inne zdarzenia. Błąd serwera przerywa oczekiwanie.
    async fn request<M: Message, R: Message + Default>(
        &mut self,
        req_type: ProtoOaPayloadType,
        msg: &M,
        expected: ProtoOaPayloadType,
    ) -> Result<R> {
        self.sender.send(req_type as u32, msg).await?;
        loop {
            let frame = read_frame(&mut self.reader).await?;
            let pt = frame.payload_type;
            let payload = frame.payload.as_deref().unwrap_or_default();
            if pt == expected as u32 {
                return Ok(R::decode(payload)?);
            }
            if pt == ProtoOaPayloadType::ProtoOaErrorRes as u32 {
                let err = ProtoOaErrorRes::decode(payload)?;
                bail!(
                    "server error {}: {}",
                    err.error_code,
                    err.description.unwrap_or_default()
                );
            }
            if pt == ProtoPayloadType::ErrorRes as u32 {
                let err = ProtoErrorRes::decode(payload)?;
                bail!(
                    "protocol error {}: {}",
                    err.error_code,
                    err.description.unwrap_or_default()
                );
            }
            debug!("skipping frame type {pt} while waiting for {expected:?}");
        }
    }

    pub async fn app_auth(&mut self, client_id: &str, client_secret: &str) -> Result<()> {
        let _res: ProtoOaApplicationAuthRes = self
            .request(
                ProtoOaPayloadType::ProtoOaApplicationAuthReq,
                &ProtoOaApplicationAuthReq {
                    payload_type: None,
                    client_id: client_id.to_string(),
                    client_secret: client_secret.to_string(),
                },
                ProtoOaPayloadType::ProtoOaApplicationAuthRes,
            )
            .await?;
        Ok(())
    }

    pub async fn account_auth(&mut self, access_token: &str, account_id: i64) -> Result<()> {
        let _res: ProtoOaAccountAuthRes = self
            .request(
                ProtoOaPayloadType::ProtoOaAccountAuthReq,
                &ProtoOaAccountAuthReq {
                    payload_type: None,
                    ctid_trader_account_id: account_id,
                    access_token: access_token.to_string(),
                },
                ProtoOaPayloadType::ProtoOaAccountAuthRes,
            )
            .await?;
        Ok(())
    }

    pub async fn symbols_list(&mut self, account_id: i64) -> Result<Vec<ProtoOaLightSymbol>> {
        let res: ProtoOaSymbolsListRes = self
            .request(
                ProtoOaPayloadType::ProtoOaSymbolsListReq,
                &ProtoOaSymbolsListReq {
                    payload_type: None,
                    ctid_trader_account_id: account_id,
                    include_archived_symbols: Some(false),
                },
                ProtoOaPayloadType::ProtoOaSymbolsListRes,
            )
            .await?;
        Ok(res.symbol)
    }

    /// Konta przypięte do access tokenu — do discovery ctidTraderAccountId
    /// (ctid ≠ login FIX; wzór użycia: examples/auth_check.rs).
    pub async fn account_list(
        &mut self,
        access_token: &str,
    ) -> Result<Vec<ProtoOaCtidTraderAccount>> {
        let res: ProtoOaGetAccountListByAccessTokenRes = self
            .request(
                ProtoOaPayloadType::ProtoOaGetAccountsByAccessTokenReq,
                &ProtoOaGetAccountListByAccessTokenReq {
                    payload_type: None,
                    access_token: access_token.to_string(),
                },
                ProtoOaPayloadType::ProtoOaGetAccountsByAccessTokenRes,
            )
            .await?;
        Ok(res.ctid_trader_account)
    }

    /// Otwarte pozycje i wiszące zlecenia konta (ProtoOAReconcileReq).
    pub async fn reconcile(&mut self, account_id: i64) -> Result<ProtoOaReconcileRes> {
        self.request(
            ProtoOaPayloadType::ProtoOaReconcileReq,
            &ProtoOaReconcileReq {
                payload_type: None,
                ctid_trader_account_id: account_id,
                return_protection_orders: None,
            },
            ProtoOaPayloadType::ProtoOaReconcileRes,
        )
        .await
    }

    /// Historia zleceń konta w oknie czasu — do wyjaśniania losu zleceń
    /// po timeoucie (odpowiednik FIX 35=H w warstwie Open API).
    pub async fn order_list(
        &mut self,
        account_id: i64,
        from_ts_ms: i64,
        to_ts_ms: i64,
    ) -> Result<Vec<ProtoOaOrder>> {
        let res: ProtoOaOrderListRes = self
            .request(
                ProtoOaPayloadType::ProtoOaOrderListReq,
                &ProtoOaOrderListReq {
                    payload_type: None,
                    ctid_trader_account_id: account_id,
                    from_timestamp: Some(from_ts_ms),
                    to_timestamp: Some(to_ts_ms),
                },
                ProtoOaPayloadType::ProtoOaOrderListRes,
            )
            .await?;
        Ok(res.order)
    }

    /// Historyczne trendbary symbolu (ProtoOAGetTrendbarsReq). Zakres w ms
    /// epoki; serwer ogranicza wielkość odpowiedzi — wołający dzieli zakres
    /// na kawałki i skleja.
    pub async fn get_trendbars(
        &mut self,
        account_id: i64,
        symbol_id: i64,
        period: ProtoOaTrendbarPeriod,
        from_ts_ms: i64,
        to_ts_ms: i64,
    ) -> Result<ProtoOaGetTrendbarsRes> {
        self.request(
            ProtoOaPayloadType::ProtoOaGetTrendbarsReq,
            &ProtoOaGetTrendbarsReq {
                payload_type: None,
                ctid_trader_account_id: account_id,
                from_timestamp: Some(from_ts_ms),
                to_timestamp: Some(to_ts_ms),
                period: period as i32,
                symbol_id,
                count: None,
            },
            ProtoOaPayloadType::ProtoOaGetTrendbarsRes,
        )
        .await
    }

    /// Pełne detale symboli (min/step/max volume, digits, schedule) —
    /// ProtoOASymbolByIdReq przyjmuje listę id.
    pub async fn symbols_by_id(
        &mut self,
        account_id: i64,
        symbol_ids: Vec<i64>,
    ) -> Result<Vec<ProtoOaSymbol>> {
        let res: ProtoOaSymbolByIdRes = self
            .request(
                ProtoOaPayloadType::ProtoOaSymbolByIdReq,
                &ProtoOaSymbolByIdReq {
                    payload_type: None,
                    ctid_trader_account_id: account_id,
                    symbol_id: symbol_ids,
                },
                ProtoOaPayloadType::ProtoOaSymbolByIdRes,
            )
            .await?;
        Ok(res.symbol)
    }

    /// Dane konta (saldo w centach, dźwignia) — ProtoOATraderReq.
    pub async fn trader(&mut self, account_id: i64) -> Result<ProtoOaTrader> {
        let res: ProtoOaTraderRes = self
            .request(
                ProtoOaPayloadType::ProtoOaTraderReq,
                &ProtoOaTraderReq {
                    payload_type: None,
                    ctid_trader_account_id: account_id,
                },
                ProtoOaPayloadType::ProtoOaTraderRes,
            )
            .await?;
        Ok(res.trader)
    }

    pub async fn subscribe_spots(&mut self, account_id: i64, symbol_ids: Vec<i64>) -> Result<()> {
        let _res: ProtoOaSubscribeSpotsRes = self
            .request(
                ProtoOaPayloadType::ProtoOaSubscribeSpotsReq,
                &ProtoOaSubscribeSpotsReq {
                    payload_type: None,
                    ctid_trader_account_id: account_id,
                    symbol_id: symbol_ids,
                    subscribe_to_spot_timestamp: Some(true),
                },
                ProtoOaPayloadType::ProtoOaSubscribeSpotsRes,
            )
            .await?;
        Ok(())
    }
}
