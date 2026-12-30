//! Szybki test tokenu Open API: app auth → account auth → lista symboli.
//! Nic nie subskrybuje, nic nie zapisuje, zero zleceń.
//!
//! Użycie: cargo run -p ctrader --example auth_check -- <config.toml>
//! (config w formacie recorder.toml: host/port/client_id/client_secret/
//!  access_token/ctid_trader_account_id na poziomie głównym)

use anyhow::{Context, Result};

fn field<'a>(toml: &'a str, key: &str) -> Option<&'a str> {
    // Minimalny parser "klucz = wartość" na poziomie głównym (do przykładu
    // wystarcza; sekcje [fix] itd. są niżej i mają inne klucze).
    for line in toml.lines() {
        let line = line.trim();
        if let Some(rest) = line.strip_prefix(key) {
            let rest = rest.trim_start();
            if let Some(v) = rest.strip_prefix('=') {
                let v = v.split('#').next().unwrap_or("").trim();
                return Some(v.trim_matches('"'));
            }
        }
    }
    None
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt().with_env_filter("info").init();
    let path = std::env::args()
        .nth(1)
        .context("podaj ścieżkę do config.toml")?;
    let txt = std::fs::read_to_string(&path)?;
    let host = field(&txt, "host").context("brak host")?.to_string();
    let port: u16 = field(&txt, "port").context("brak port")?.parse()?;
    let client_id = field(&txt, "client_id")
        .context("brak client_id")?
        .to_string();
    let client_secret = field(&txt, "client_secret")
        .context("brak client_secret")?
        .to_string();
    let access_token = field(&txt, "access_token")
        .context("brak access_token")?
        .to_string();
    let account_id: i64 = field(&txt, "ctid_trader_account_id")
        .context("brak ctid_trader_account_id")?
        .parse()?;

    println!("łączę z {host}:{port}…");
    let mut s = ctrader::connect(&host, port).await?;
    s.app_auth(&client_id, &client_secret).await?;
    println!("app auth: OK");

    // ctidTraderAccountId (Open API) ≠ login konta (FIX/UI). Pobieramy
    // listę kont przypiętych do tokenu i dopasowujemy po traderLogin.
    use ctrader::proto::*;
    s.sender()
        .send(
            ProtoOaPayloadType::ProtoOaGetAccountsByAccessTokenReq as u32,
            &ProtoOaGetAccountListByAccessTokenReq {
                payload_type: None,
                access_token: access_token.clone(),
            },
        )
        .await?;
    let mut ctid_id: Option<u64> = None;
    loop {
        match s.next_event().await? {
            ctrader::Event::Other(pt, frame)
                if pt == ProtoOaPayloadType::ProtoOaGetAccountsByAccessTokenRes as u32 =>
            {
                use prost::Message as _;
                let res = ProtoOaGetAccountListByAccessTokenRes::decode(
                    frame.payload.as_deref().unwrap_or_default(),
                )?;
                println!(
                    "konta przypięte do tokenu: {}",
                    res.ctid_trader_account.len()
                );
                for a in &res.ctid_trader_account {
                    println!(
                        "  ctidTraderAccountId={} traderLogin={:?} live={:?}",
                        a.ctid_trader_account_id, a.trader_login, a.is_live
                    );
                    if a.trader_login == Some(account_id) && a.is_live != Some(true) {
                        ctid_id = Some(a.ctid_trader_account_id);
                    }
                }
                break;
            }
            ctrader::Event::Error(e) => {
                anyhow::bail!("błąd listy kont: {:?} {:?}", e.error_code, e.description)
            }
            _ => continue,
        }
    }
    let ctid_id =
        ctid_id.with_context(|| format!("token nie obejmuje konta demo o loginie {account_id}"))?;
    let account_id = ctid_id as i64;
    s.account_auth(&access_token, account_id).await?;
    println!("account auth (ctid {account_id}): OK");
    let symbols = s.symbols_list(account_id).await?;
    println!("symbole dostępne: {}", symbols.len());
    for name in ["XAUUSD", "EURUSD", "US500"] {
        let found = symbols
            .iter()
            .any(|x| x.symbol_name.as_deref() == Some(name));
        println!("  {name}: {}", if found { "jest" } else { "BRAK" });
    }
    println!("TOKEN DZIAŁA.");
    Ok(())
}
