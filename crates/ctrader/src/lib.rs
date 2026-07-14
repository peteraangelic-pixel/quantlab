//! Klient cTrader Open API (protobuf over TLS/TCP).
//!
//! Protokół: każda ramka to 4-bajtowa długość big-endian + zserializowany
//! `ProtoMessage` (payloadType + payload). Endpointy: demo.ctraderapi.com:5035
//! / live.ctraderapi.com:5035.

pub mod proto {
    #![allow(clippy::all)]
    include!(concat!(env!("OUT_DIR"), "/_.rs"));
}

mod client;
mod codec;

pub use client::{connect, CTraderSession, Event, FrameSender};
