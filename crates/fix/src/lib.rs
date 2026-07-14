//! Minimalny klient FIX 4.4 pod cTrader (sesja QUOTE — strumień cen).
//!
//! Dlaczego FIX obok Open API: FIX działa od razu na hasło konta (bez
//! zatwierdzania aplikacji KYC w openapi.ctrader.com), więc odblokowuje
//! zbieranie danych. Docelowo Open API pozostaje głównym kanałem (bogatszy
//! zakres: historia, symbole, zlecenia z etykietami).

pub mod msg;
pub mod session;

pub use msg::{parse_sending_time, RawMsg};
pub use session::{connect, FixConfig, FixReceiver, FixSender};
