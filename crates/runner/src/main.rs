//! runner — agenci NA ŻYWO na koncie demo przez cTrader Open API
//! (kanoniczny silnik wykonawczy wg DECISIONS.md; FIX TRADE zostaje
//! harnessem testowym w crates/trader).
//!
//! Kontrakt bezpieczeństwa (dziedziczony z crates/trader):
//! - ALLOWLISTA: host demo.ctraderapi.com + konto demo (is_live != true)
//!   + login z safety::ALLOWED_LOGINS; ctidTraderAccountId zawsze przez
//!   discovery listą kont tokenu (ctid ≠ login FIX),
//! - AUDYT JSONL: intencja PRZED wysłaniem, każdy exec, wynik; stany
//!   niepewne (timeout po wysłaniu) blokują otwarcia do `reconcile`,
//! - KILL-SWITCH: plik ops/KILL_SWITCH blokuje otwarcia (zamknięcia
//!   zawsze dozwolone),
//! - LIMITY: [trader] z configu (max pozycji, max zleceń/dzień) + sufity
//!   wolumenu per symbol; JEDNO zlecenie w locie naraz,
//! - STRAŻNIK JEDNOSTEK: pierwszy fill weryfikuje wolumen pozycji
//!   (Open API: 0.01 jednostki bazowej, 1 oz XAUUSD = 100) — niezgodność
//!   zatrzymuje otwarcia.
//!
//! Agenci: trend_follower z bramką okien zmienności vs bez bramki (LIVE),
//! ich papierowe bliźniaki + kontrole losowe (PAPIER) — wszystko na tym
//! samym strumieniu spotów w jednym procesie. LLM (LM Studio) tylko
//! raportuje okresowo — nigdy nie decyduje.
//!
//! Użycie:
//!   runner <config.toml> run [--duration-min N] [--paper-only] [--no-flatten]
//!   runner <config.toml> reconcile

mod agents;
mod report;
mod safety;

use std::time::Duration;

use agents::{
    commission_per_unit_side, PaperBook, RandomAgent, Strategy, TrendFollower, TrendParams,
};
use anyhow::{bail, ensure, Context, Result};
use ctrader::proto::*;
use ctrader::{CTraderSession, Event, FrameSender};
use safety::Audit;
use serde::Deserialize;
use serde_json::{json, Value};
use tracing::{error, info, warn};

fn now_ms() -> i64 {
    chrono::Utc::now().timestamp_millis()
}

const PRICE_SCALE: f64 = 100_000.0;

fn money(raw: Option<i64>, digits: Option<u32>) -> f64 {
    raw.unwrap_or(0) as f64 / 10f64.powi(digits.unwrap_or(2) as i32)
}

// ------------------------------- konfiguracja -------------------------------

#[derive(Debug, Deserialize)]
struct Cfg {
    host: Option<String>,
    port: Option<u16>,
    client_id: Option<String>,
    client_secret: Option<String>,
    access_token: Option<String>,
    ctid_trader_account_id: Option<i64>,
    #[serde(default)]
    trader: TraderSection,
    #[serde(default)]
    runner: RunnerSection,
}

/// Limity globalne — te same co w crates/trader, domyślnie SZEROKIE
/// (demo = poligon; zaostrzamy dopiero przy koncie realnym).
#[derive(Debug, Deserialize)]
struct TraderSection {
    #[serde(default = "d_max_open_positions")]
    max_open_positions: usize,
    #[serde(default = "d_max_daily_orders")]
    max_daily_orders: usize,
}

impl Default for TraderSection {
    fn default() -> Self {
        Self {
            max_open_positions: d_max_open_positions(),
            max_daily_orders: d_max_daily_orders(),
        }
    }
}
fn d_max_open_positions() -> usize {
    50
}
fn d_max_daily_orders() -> usize {
    500
}

#[derive(Debug, Deserialize)]
struct RunnerSection {
    #[serde(default = "d_symbol")]
    symbol: String,
    #[serde(default = "d_qty")]
    qty: f64,
    #[serde(default = "d_lookback_ms")]
    lookback_ms: i64,
    #[serde(default = "d_enter_bp")]
    enter_bp: f64,
    #[serde(default = "d_trail_bp")]
    trail_bp: f64,
    #[serde(default = "d_max_hold_ms")]
    max_hold_ms: i64,
    #[serde(default = "d_cooldown_ms")]
    cooldown_ms: i64,
    #[serde(default = "d_order_timeout_s")]
    order_timeout_s: i64,
    #[serde(default = "d_report_interval_min")]
    report_interval_min: u64,
    #[serde(default = "d_llm_base_url")]
    llm_base_url: String,
    #[serde(default = "d_llm_model_hint")]
    llm_model_hint: String,
    #[serde(default = "d_audit_path")]
    audit_path: String,
    #[serde(default = "d_stats_path")]
    stats_path: String,
    #[serde(default = "d_experiments_path")]
    experiments_path: String,
}

impl Default for RunnerSection {
    fn default() -> Self {
        toml::from_str("").expect("domyślny RunnerSection")
    }
}
fn d_symbol() -> String {
    "XAUUSD".into()
}
fn d_qty() -> f64 {
    1.0
}
fn d_lookback_ms() -> i64 {
    10_000
}
fn d_enter_bp() -> f64 {
    5.0
}
fn d_trail_bp() -> f64 {
    5.0
}
fn d_max_hold_ms() -> i64 {
    300_000
}
fn d_cooldown_ms() -> i64 {
    30_000
}
fn d_order_timeout_s() -> i64 {
    20
}
fn d_report_interval_min() -> u64 {
    30
}
fn d_llm_base_url() -> String {
    "http://127.0.0.1:1234".into()
}
fn d_llm_model_hint() -> String {
    "gemma-3-4b".into()
}
fn d_audit_path() -> String {
    "data/runner_audit.jsonl".into()
}
fn d_stats_path() -> String {
    "data/runner_stats.jsonl".into()
}
fn d_experiments_path() -> String {
    "research/experiments.jsonl".into()
}

// --------------------------------- agenci -----------------------------------

#[derive(Debug, Clone, Copy, PartialEq)]
enum Mode {
    Live,
    Paper,
}

struct AgentSlot {
    name: String,
    mode: Mode,
    strategy: Box<dyn Strategy>,
    /// Papierowa księga — u agentów LIVE nieużywana (zawsze pusta).
    book: PaperBook,
    // Stan live:
    position_units: f64,
    position_id: Option<i64>,
    entry_price: f64,
    open_commission_usd: f64,
    realized_net_usd: f64,
    round_trips: u32,
    halted: bool,
}

impl AgentSlot {
    fn new(name: &str, mode: Mode, strategy: Box<dyn Strategy>, symbol: &str) -> Self {
        Self {
            name: name.to_string(),
            mode,
            strategy,
            book: PaperBook::new(commission_per_unit_side(symbol)),
            position_units: 0.0,
            position_id: None,
            entry_price: 0.0,
            open_commission_usd: 0.0,
            realized_net_usd: 0.0,
            round_trips: 0,
            halted: false,
        }
    }

    fn position(&self) -> f64 {
        match self.mode {
            Mode::Live => self.position_units,
            Mode::Paper => self.book.position,
        }
    }
}

fn build_agents(r: &RunnerSection, paper_only: bool) -> Vec<AgentSlot> {
    let base = TrendParams {
        qty: r.qty,
        lookback_ms: r.lookback_ms,
        enter_bp: r.enter_bp,
        trail_bp: r.trail_bp,
        max_hold_ms: r.max_hold_ms,
        cooldown_ms: r.cooldown_ms,
        gate_vol_windows: false,
    };
    let gated = TrendParams {
        gate_vol_windows: true,
        ..base.clone()
    };
    let live_mode = if paper_only { Mode::Paper } else { Mode::Live };
    let sym = &r.symbol;
    let mut out = vec![
        AgentSlot::new(
            "live_trend_gated",
            live_mode,
            Box::new(TrendFollower::new(sym, gated.clone())),
            sym,
        ),
        AgentSlot::new(
            "live_trend_free",
            live_mode,
            Box::new(TrendFollower::new(sym, base.clone())),
            sym,
        ),
        AgentSlot::new(
            "paper_trend_gated",
            Mode::Paper,
            Box::new(TrendFollower::new(sym, gated)),
            sym,
        ),
        AgentSlot::new(
            "paper_trend_free",
            Mode::Paper,
            Box::new(TrendFollower::new(sym, base)),
            sym,
        ),
    ];
    for seed in 1..=3u64 {
        out.push(AgentSlot::new(
            &format!("paper_random_{seed}"),
            Mode::Paper,
            Box::new(RandomAgent::new(r.qty, 30_000, 0.2, seed)),
            sym,
        ));
    }
    out
}

// ------------------------------ zlecenia live -------------------------------

#[derive(Debug, Clone, Copy, PartialEq)]
enum PendingKind {
    Open,
    Close,
}

struct Pending {
    cl_ord_id: String,
    agent_idx: usize,
    kind: PendingKind,
    side_sign: f64,
    volume: i64,
    sent_ts_ms: i64,
    filled_volume: i64,
}

struct LiveState {
    account_id: i64,
    symbol_id: i64,
    symbol: String,
    audit: Audit,
    agents: Vec<AgentSlot>,
    pending: Option<Pending>,
    halt_opens: bool,
    halt_reason: String,
    daily_intents: usize,
    daily_day: String,
    open_positions: usize,
    unit_guard_done: bool,
    last_bid: f64,
    last_ask: f64,
    ticks: u64,
    max_open_positions: usize,
    max_daily_orders: usize,
    order_timeout_ms: i64,
    session_start_ms: i64,
}

impl LiveState {
    fn stats(&self) -> Value {
        let agents: Vec<Value> = self
            .agents
            .iter()
            .map(|a| {
                let (net, unrealized) = match a.mode {
                    Mode::Paper => (a.book.equity(self.last_bid, self.last_ask), 0.0),
                    Mode::Live => {
                        let mid = (self.last_bid + self.last_ask) / 2.0;
                        let unreal = if a.position_units != 0.0 {
                            (mid - a.entry_price) * a.position_units
                        } else {
                            0.0
                        };
                        (a.realized_net_usd + unreal, unreal)
                    }
                };
                let trades = match a.mode {
                    Mode::Paper => a.book.trades,
                    Mode::Live => a.round_trips * 2,
                };
                json!({
                    "name": a.name,
                    "mode": if a.mode == Mode::Live { "live" } else { "paper" },
                    "position_units": a.position(),
                    "trades": trades,
                    "net_usd": net,
                    "unrealized_usd": unrealized,
                    "halted": a.halted,
                })
            })
            .collect();
        json!({
            "kind": "runner_stats",
            "symbol": self.symbol,
            "session_min": (now_ms() - self.session_start_ms) / 60_000,
            "ticks": self.ticks,
            "bid": self.last_bid,
            "ask": self.last_ask,
            "pending": self.pending.as_ref().map(|p| p.cl_ord_id.clone()),
            "halt_opens": self.halt_opens,
            "halt_reason": self.halt_reason,
            "daily_intents": self.daily_intents,
            "agents": agents,
        })
    }

    fn open_gate(&mut self, qty: f64) -> Result<()> {
        ensure!(!self.halt_opens, "otwarcia zatrzymane: {}", self.halt_reason);
        safety::ensure_no_kill_switch()?;
        safety::check_qty(&self.symbol, qty)?;
        let today = safety::today_utc();
        if today != self.daily_day {
            self.daily_day = today;
            self.daily_intents = 0;
        }
        ensure!(
            self.daily_intents < self.max_daily_orders,
            "limit dzienny {} zleceń wyczerpany",
            self.max_daily_orders
        );
        ensure!(
            self.open_positions < self.max_open_positions,
            "limit {} otwartych pozycji osiągnięty",
            self.max_open_positions
        );
        Ok(())
    }

    async fn send_order(
        &mut self,
        sender: &FrameSender,
        agent_idx: usize,
        kind: PendingKind,
        side_sign: f64,
        qty_units: f64,
        position_id: Option<i64>,
    ) -> Result<()> {
        let volume = safety::volume_cents(qty_units)?;
        let cl_ord_id = format!("qlr{}-{}", now_ms(), agent_idx);
        let agent = &self.agents[agent_idx].name;
        self.audit.append(json!({
            "event": "intent",
            "agent": agent,
            "cl_ord_id": cl_ord_id,
            "kind": if kind == PendingKind::Open { "open" } else { "close" },
            "symbol_id": self.symbol_id,
            "side": if side_sign > 0.0 { "buy" } else { "sell" },
            "qty_units": qty_units,
            "volume": volume,
            "position_id": position_id,
        }))?;
        sender
            .send(
                ProtoOaPayloadType::ProtoOaNewOrderReq as u32,
                &ProtoOaNewOrderReq {
                    payload_type: None,
                    ctid_trader_account_id: self.account_id,
                    symbol_id: self.symbol_id,
                    order_type: ProtoOaOrderType::Market as i32,
                    trade_side: if side_sign > 0.0 {
                        ProtoOaTradeSide::Buy as i32
                    } else {
                        ProtoOaTradeSide::Sell as i32
                    },
                    volume,
                    limit_price: None,
                    stop_price: None,
                    time_in_force: None,
                    expiration_timestamp: None,
                    stop_loss: None,
                    take_profit: None,
                    comment: None,
                    base_slippage_price: None,
                    slippage_in_points: None,
                    label: Some(format!("runner:{agent}")),
                    position_id,
                    client_order_id: Some(cl_ord_id.clone()),
                    relative_stop_loss: None,
                    relative_take_profit: None,
                    guaranteed_stop_loss: None,
                    trailing_stop_loss: None,
                    stop_trigger_method: None,
                },
            )
            .await?;
        self.daily_intents += 1;
        self.pending = Some(Pending {
            cl_ord_id,
            agent_idx,
            kind,
            side_sign,
            volume,
            sent_ts_ms: now_ms(),
            filled_volume: 0,
        });
        Ok(())
    }

    /// Agent live chce zmienić pozycję na `target` (jednostki podpisane).
    async fn live_target(&mut self, sender: &FrameSender, idx: usize, target: f64) -> Result<()> {
        if self.pending.is_some() || self.agents[idx].halted {
            return Ok(()); // jedno zlecenie w locie; strategia ponowi sygnał
        }
        let current = self.agents[idx].position_units;
        if target == current {
            return Ok(());
        }
        if current == 0.0 && target != 0.0 {
            if let Err(e) = self.open_gate(target.abs()) {
                // Bramka odmawia — to nie błąd sesji; logujemy i jedziemy.
                info!("odmowa otwarcia ({}): {e:#}", self.agents[idx].name);
                return Ok(());
            }
            self.send_order(sender, idx, PendingKind::Open, target.signum(), target.abs(), None)
                .await
        } else {
            // Zamknięcie (także krok pierwszy ewentualnego odwrócenia).
            let pos_id = self.agents[idx].position_id;
            self.send_order(
                sender,
                idx,
                PendingKind::Close,
                -current.signum(),
                current.abs(),
                pos_id,
            )
            .await
        }
    }

    async fn on_spot(&mut self, sender: &FrameSender, spot: &ProtoOaSpotEvent) -> Result<()> {
        if spot.symbol_id != self.symbol_id {
            return Ok(());
        }
        if let Some(b) = spot.bid {
            self.last_bid = b as f64 / PRICE_SCALE;
        }
        if let Some(a) = spot.ask {
            self.last_ask = a as f64 / PRICE_SCALE;
        }
        if self.last_bid <= 0.0 || self.last_ask <= 0.0 {
            return Ok(());
        }
        self.ticks += 1;
        let ts = now_ms();
        let (bid, ask) = (self.last_bid, self.last_ask);
        for idx in 0..self.agents.len() {
            let position = self.agents[idx].position();
            let decision = self.agents[idx].strategy.on_tick(ts, bid, ask, position);
            let Some(target) = decision else { continue };
            match self.agents[idx].mode {
                Mode::Paper => self.agents[idx].book.trade_to(target, bid, ask),
                Mode::Live => self.live_target(sender, idx, target).await?,
            }
        }
        Ok(())
    }

    fn on_exec(&mut self, e: &ProtoOaExecutionEvent) -> Result<()> {
        let Some(order) = &e.order else {
            return Ok(());
        };
        let cl = order.client_order_id.as_deref().unwrap_or("");
        let Some(p) = &mut self.pending else {
            if e.execution_type != ProtoOaExecutionType::Swap as i32 {
                warn!("exec bez oczekującego zlecenia (cl={cl}, typ={})", e.execution_type);
            }
            return Ok(());
        };
        if cl != p.cl_ord_id {
            warn!("exec dla obcego zlecenia: {cl} (czekam na {})", p.cl_ord_id);
            return Ok(());
        }
        let etype = e.execution_type;
        if etype == ProtoOaExecutionType::OrderAccepted as i32 {
            self.audit.append(json!({
                "event": "exec", "cl_ord_id": p.cl_ord_id, "status": "accepted",
            }))?;
            return Ok(());
        }
        if etype == ProtoOaExecutionType::OrderFilled as i32
            || etype == ProtoOaExecutionType::OrderPartialFill as i32
        {
            let deal = e.deal.as_ref();
            let fill_vol = deal.map(|d| d.filled_volume).unwrap_or(0);
            let price = deal.and_then(|d| d.execution_price).unwrap_or(0.0);
            let digits = deal.and_then(|d| d.money_digits);
            let commission = deal.map(|d| money(d.commission, digits)).unwrap_or(0.0);
            let pos_id = deal.map(|d| d.position_id).or(order.position_id);
            p.filled_volume += fill_vol;
            self.audit.append(json!({
                "event": "exec", "cl_ord_id": p.cl_ord_id,
                "status": if etype == ProtoOaExecutionType::OrderFilled as i32 { "filled" } else { "partial" },
                "price": price, "filled_volume": fill_vol,
                "commission_usd": commission, "pos_id": pos_id,
            }))?;

            let terminal = order.order_status == ProtoOaOrderStatus::OrderStatusFilled as i32;
            if !terminal {
                return Ok(());
            }
            let (agent_idx, kind, side_sign, filled, cl_ord_id) =
                (p.agent_idx, p.kind, p.side_sign, p.filled_volume, p.cl_ord_id.clone());
            let expected_volume = p.volume;
            self.pending = None;

            let agent = &mut self.agents[agent_idx];
            match kind {
                PendingKind::Open => {
                    agent.position_units = side_sign * filled as f64 / 100.0;
                    agent.position_id = pos_id;
                    agent.entry_price = price;
                    agent.open_commission_usd = commission;
                    self.open_positions += 1;
                    // Strażnik jednostek: wolumen pozycji z serwera musi być
                    // równy wysłanemu (0.01 jednostki bazowej).
                    if !self.unit_guard_done {
                        self.unit_guard_done = true;
                        let server_vol = e.position.as_ref().map(|ps| ps.trade_data.volume);
                        if server_vol != Some(expected_volume) {
                            self.halt_opens = true;
                            self.halt_reason = format!(
                                "INTERPRETACJA JEDNOSTEK: wysłano volume={expected_volume}, \
                                 serwer widzi {server_vol:?}"
                            );
                            error!("{}", self.halt_reason);
                            self.audit.append(json!({
                                "event": "unit_mismatch", "cl_ord_id": cl_ord_id,
                                "sent": expected_volume, "server": server_vol,
                            }))?;
                        } else {
                            info!("strażnik jednostek OK: volume {expected_volume} potwierdzony");
                        }
                    }
                }
                PendingKind::Close => {
                    let cpd = deal.and_then(|d| d.close_position_detail.as_ref());
                    let gross = cpd.map(|c| money(Some(c.gross_profit), digits)).unwrap_or(0.0);
                    let swap = cpd.map(|c| money(Some(c.swap), digits)).unwrap_or(0.0);
                    let close_comm = commission;
                    let net = gross + swap + close_comm + agent.open_commission_usd;
                    agent.realized_net_usd += net;
                    agent.round_trips += 1;
                    agent.position_units = 0.0;
                    agent.position_id = None;
                    agent.open_commission_usd = 0.0;
                    self.open_positions = self.open_positions.saturating_sub(1);
                    self.audit.append(json!({
                        "event": "pnl", "cl_ord_id": cl_ord_id, "agent": agent.name,
                        "gross_usd": gross, "swap_usd": swap,
                        "commission_close_usd": close_comm, "net_usd": net,
                    }))?;
                    info!(
                        "{}: round-trip #{} net {net:+.2} USD (gross {gross:+.2})",
                        agent.name, agent.round_trips
                    );
                }
            }
            self.audit.append(json!({
                "event": "outcome", "cl_ord_id": cl_ord_id, "status": "filled",
                "pos_id": pos_id,
            }))?;
            return Ok(());
        }
        // Reject / cancel / expire — terminalne bez fill.
        let status = if etype == ProtoOaExecutionType::OrderRejected as i32 {
            "rejected"
        } else if etype == ProtoOaExecutionType::OrderCancelled as i32 {
            "cancelled"
        } else if etype == ProtoOaExecutionType::OrderExpired as i32 {
            "expired"
        } else {
            warn!("nieobsłużony typ exec {etype} dla {}", p.cl_ord_id);
            return Ok(());
        };
        let cl_ord_id = p.cl_ord_id.clone();
        self.pending = None;
        warn!("zlecenie {cl_ord_id}: {status}");
        self.audit.append(json!({
            "event": "outcome", "cl_ord_id": cl_ord_id, "status": status,
            "error_code": e.error_code,
        }))?;
        Ok(())
    }

    fn on_order_error(&mut self, e: &ProtoOaOrderErrorEvent) -> Result<()> {
        let Some(p) = &self.pending else {
            warn!("ORDER_ERROR bez oczekującego zlecenia: {} {:?}", e.error_code, e.description);
            return Ok(());
        };
        let cl_ord_id = p.cl_ord_id.clone();
        self.pending = None;
        warn!("zlecenie {cl_ord_id} odrzucone: {} {:?}", e.error_code, e.description);
        self.audit.append(json!({
            "event": "outcome", "cl_ord_id": cl_ord_id, "status": "rejected",
            "error_code": e.error_code, "note": e.description,
        }))?;
        Ok(())
    }

    /// Timeout zlecenia w locie = stan NIEPEWNY: audyt, stop otwarć,
    /// agent zamrożony do rekonsyliacji. NIE ponawiamy.
    fn check_pending_timeout(&mut self) -> Result<()> {
        let Some(p) = &self.pending else { return Ok(()) };
        if now_ms() - p.sent_ts_ms < self.order_timeout_ms {
            return Ok(());
        }
        let (cl_ord_id, agent_idx) = (p.cl_ord_id.clone(), p.agent_idx);
        self.pending = None;
        self.halt_opens = true;
        self.halt_reason = format!("stan niepewny {cl_ord_id} — wymagany reconcile");
        self.agents[agent_idx].halted = true;
        error!(
            "TIMEOUT zlecenia {cl_ord_id} — stan NIEPEWNY, otwarcia zatrzymane, \
             agent {} zamrożony. Po sesji: runner <config> reconcile",
            self.agents[agent_idx].name
        );
        self.audit.append(json!({
            "event": "uncertain", "cl_ord_id": cl_ord_id,
            "note": "timeout oczekiwania na ExecutionEvent",
        }))?;
        Ok(())
    }
}

// ------------------------------ sesja / setup -------------------------------

struct Connected {
    session: CTraderSession,
    account_id: i64,
    symbol_id: i64,
}

/// Łączy, autoryzuje i subskrybuje spoty. ctid przez discovery:
/// token → lista kont → dopasowanie po traderLogin LUB ctid, tylko demo.
async fn connect_session(cfg: &Cfg) -> Result<Connected> {
    let host = cfg.host.as_deref().context("brak `host` w configu")?;
    safety::check_host(host)?;
    let port = cfg.port.context("brak `port`")?;
    let client_id = cfg.client_id.as_deref().context("brak `client_id`")?;
    let client_secret = cfg.client_secret.as_deref().context("brak `client_secret`")?;
    let access_token = cfg.access_token.as_deref().context("brak `access_token`")?;
    let cfg_id = cfg
        .ctid_trader_account_id
        .context("brak `ctid_trader_account_id`")?;

    let mut session = ctrader::connect(host, port).await?;
    session.app_auth(client_id, client_secret).await?;
    let accounts = session.account_list(access_token).await?;
    let mut found: Option<(i64, i64)> = None; // (ctid, login)
    for a in &accounts {
        let login = a.trader_login.unwrap_or(-1);
        if (login == cfg_id || a.ctid_trader_account_id as i64 == cfg_id)
            && a.is_live != Some(true)
        {
            found = Some((a.ctid_trader_account_id as i64, login));
        }
    }
    let (ctid, login) =
        found.with_context(|| format!("token nie obejmuje konta demo o id/loginie {cfg_id}"))?;
    ensure!(
        safety::ALLOWED_LOGINS.contains(&login),
        "ODMOWA: login {login} poza allowlistą {:?}",
        safety::ALLOWED_LOGINS
    );
    session.account_auth(access_token, ctid).await?;
    info!("zalogowano: ctid {ctid} (login {login}, demo)");

    let symbols = session.symbols_list(ctid).await?;
    let symbol_id = symbols
        .iter()
        .find(|s| s.symbol_name.as_deref() == Some(cfg.runner.symbol.as_str()))
        .map(|s| s.symbol_id)
        .with_context(|| format!("symbol {} nieznany u brokera", cfg.runner.symbol))?;
    session.subscribe_spots(ctid, vec![symbol_id]).await?;
    info!("subskrypcja spotów {} (id {symbol_id})", cfg.runner.symbol);
    Ok(Connected {
        session,
        account_id: ctid,
        symbol_id,
    })
}

// ---------------------------------- run -------------------------------------

#[allow(clippy::too_many_lines)]
async fn run(cfg: Cfg, args: &[String]) -> Result<()> {
    let paper_only = args.iter().any(|a| a == "--paper-only");
    let no_flatten = args.iter().any(|a| a == "--no-flatten");
    let duration_min: Option<i64> = args
        .iter()
        .position(|a| a == "--duration-min")
        .and_then(|i| args.get(i + 1))
        .map(|v| v.parse())
        .transpose()
        .context("--duration-min wymaga liczby minut")?;

    let audit = Audit::open(&cfg.runner.audit_path)?;
    let audit_text = audit.read();
    let unresolved = safety::unresolved_intents(&audit_text);
    if !paper_only {
        ensure!(
            unresolved.is_empty(),
            "w audycie {} niepewnych zleceń — najpierw: runner <config> reconcile",
            unresolved.len()
        );
    }

    let mut st = LiveState {
        account_id: 0,
        symbol_id: 0,
        symbol: cfg.runner.symbol.clone(),
        audit,
        agents: build_agents(&cfg.runner, paper_only),
        pending: None,
        halt_opens: false,
        halt_reason: String::new(),
        daily_intents: safety::intents_on_day(&audit_text, &safety::today_utc()),
        daily_day: safety::today_utc(),
        open_positions: 0,
        unit_guard_done: false,
        last_bid: 0.0,
        last_ask: 0.0,
        ticks: 0,
        max_open_positions: cfg.trader.max_open_positions,
        max_daily_orders: cfg.trader.max_daily_orders,
        order_timeout_ms: cfg.runner.order_timeout_s * 1000,
        session_start_ms: now_ms(),
    };
    info!(
        "start: {} agentów ({} live), symbol {}, qty {}, limity: {} pozycji / {} zleceń dziennie{}",
        st.agents.len(),
        st.agents.iter().filter(|a| a.mode == Mode::Live).count(),
        st.symbol,
        cfg.runner.qty,
        st.max_open_positions,
        st.max_daily_orders,
        duration_min.map(|d| format!(", czas {d} min")).unwrap_or_default()
    );

    let deadline = duration_min.map(|d| now_ms() + d * 60_000);
    let report_every_ms = (cfg.runner.report_interval_min * 60_000) as i64;
    let mut next_report_ms = now_ms() + report_every_ms;
    let mut llm_task: Option<tokio::task::JoinHandle<()>> = None;
    let mut reconnects = 0u32;

    'outer: loop {
        let conn = match connect_session(&cfg).await {
            Ok(c) => c,
            Err(e) => {
                reconnects += 1;
                if reconnects > 10 {
                    bail!("połączenie nieosiągalne po 10 próbach: {e:#}");
                }
                warn!("łączenie nieudane ({e:#}) — próba {reconnects}/10 za 5 s");
                tokio::time::sleep(Duration::from_secs(5)).await;
                continue;
            }
        };
        let mut session = conn.session;
        st.account_id = conn.account_id;
        st.symbol_id = conn.symbol_id;
        let sender = session.sender();

        // Heartbeat co 10 s, dopóki sesja żyje.
        let hb = sender.clone();
        let hb_task = tokio::spawn(async move {
            let mut iv = tokio::time::interval(Duration::from_secs(10));
            loop {
                iv.tick().await;
                if hb.heartbeat().await.is_err() {
                    break;
                }
            }
        });

        let mut ticker = tokio::time::interval(Duration::from_secs(1));
        let disconnect_reason: String;
        loop {
            tokio::select! {
                ev = session.next_event() => match ev {
                    Ok(Event::Spot(s)) => st.on_spot(&sender, &s).await?,
                    Ok(Event::ExecutionEvent(e)) => st.on_exec(&e)?,
                    Ok(Event::OrderError(e)) => st.on_order_error(&e)?,
                    Ok(Event::Error(e)) => {
                        error!("błąd serwera {}: {:?}", e.error_code, e.description);
                    }
                    Ok(Event::Heartbeat) => {}
                    Ok(Event::Other(pt, _)) => tracing::debug!("ramka {pt}"),
                    Err(e) => {
                        disconnect_reason = format!("{e:#}");
                        break;
                    }
                },
                _ = ticker.tick() => {
                    st.check_pending_timeout()?;
                    let now = now_ms();
                    if now >= next_report_ms {
                        next_report_ms = now + report_every_ms;
                        let stats = st.stats();
                        report::append_jsonl(&cfg.runner.stats_path, stats.clone())?;
                        info!("snapshot: {stats}");
                        // Raport LLM w tle — nie blokuje pętli zdarzeń.
                        if llm_task.as_ref().map(|t| t.is_finished()).unwrap_or(true) {
                            let (url, hint, path) = (
                                cfg.runner.llm_base_url.clone(),
                                cfg.runner.llm_model_hint.clone(),
                                cfg.runner.stats_path.clone(),
                            );
                            llm_task = Some(tokio::spawn(async move {
                                let out = tokio::task::spawn_blocking(move || {
                                    report::llm_report(&url, &hint, &stats)
                                })
                                .await;
                                match out {
                                    Ok(Ok(text)) => {
                                        info!("raport LLM:\n{text}");
                                        let _ = report::append_jsonl(
                                            &path,
                                            json!({"kind": "llm_report", "text": text}),
                                        );
                                    }
                                    Ok(Err(e)) => warn!("raport LLM niedostępny: {e:#}"),
                                    Err(e) => warn!("task LLM: {e}"),
                                }
                            }));
                        }
                    }
                    if deadline.is_some_and(|d| now >= d) {
                        info!("upłynął zadany czas sesji");
                        hb_task.abort();
                        break 'outer;
                    }
                },
                _ = tokio::signal::ctrl_c() => {
                    info!("Ctrl+C — kończę sesję");
                    hb_task.abort();
                    break 'outer;
                }
            }
        }
        hb_task.abort();
        // Rozłączenie w trakcie: zlecenie w locie = stan niepewny.
        if let Some(p) = st.pending.take() {
            st.halt_opens = true;
            st.halt_reason = format!("rozłączenie z zleceniem {} w locie", p.cl_ord_id);
            st.agents[p.agent_idx].halted = true;
            st.audit.append(json!({
                "event": "uncertain", "cl_ord_id": p.cl_ord_id,
                "note": format!("rozłączenie: {disconnect_reason}"),
            }))?;
        }
        reconnects += 1;
        if reconnects > 10 {
            bail!("sesja zrywana zbyt często ({disconnect_reason})");
        }
        warn!("rozłączono ({disconnect_reason}) — reconnect {reconnects}/10 za 5 s");
        tokio::time::sleep(Duration::from_secs(5)).await;
    }

    // Zamknięcie sesji: spłaszczamy pozycje live (chyba że --no-flatten).
    if !no_flatten {
        if let Err(e) = flatten(&cfg, &mut st).await {
            error!(
                "spłaszczanie nieudane: {e:#} — pozycje mogą być otwarte; \
                 uruchom: runner <config> reconcile"
            );
        }
    }

    let final_stats = st.stats();
    report::append_jsonl(&cfg.runner.stats_path, final_stats.clone())?;
    let session_min = (now_ms() - st.session_start_ms) / 60_000;
    report::append_jsonl(
        &cfg.runner.experiments_path,
        json!({
            "kind": "live_runner_session",
            "symbol": st.symbol,
            "duration_min": session_min,
            "ticks": st.ticks,
            "paper_only": paper_only,
            "agents": final_stats["agents"],
            "halt_opens": st.halt_opens,
            "halt_reason": st.halt_reason,
        }),
    )?;
    println!("=== KONIEC SESJI ({session_min} min, {} ticków) ===", st.ticks);
    for a in final_stats["agents"].as_array().into_iter().flatten() {
        println!(
            "  {} [{}] trades={} net={:+.2} USD pos={}",
            a["name"].as_str().unwrap_or("?"),
            a["mode"].as_str().unwrap_or("?"),
            a["trades"],
            a["net_usd"].as_f64().unwrap_or(0.0),
            a["position_units"]
        );
    }
    if st.halt_opens {
        println!("UWAGA: sesja kończyła z haltem otwarć: {}", st.halt_reason);
        println!("Uruchom: runner <config> reconcile");
    }
    Ok(())
}

/// Zamyka wszystkie otwarte pozycje live sekwencyjnie na świeżej sesji.
async fn flatten(cfg: &Cfg, st: &mut LiveState) -> Result<()> {
    let open: Vec<usize> = st
        .agents
        .iter()
        .enumerate()
        .filter(|(_, a)| a.mode == Mode::Live && a.position_units != 0.0)
        .map(|(i, _)| i)
        .collect();
    if open.is_empty() {
        return Ok(());
    }
    info!("spłaszczam {} pozycji live…", open.len());
    let conn = connect_session(cfg).await?;
    let mut session = conn.session;
    st.account_id = conn.account_id;
    st.symbol_id = conn.symbol_id;
    let sender = session.sender();
    for idx in open {
        let current = st.agents[idx].position_units;
        let pos_id = st.agents[idx].position_id;
        st.send_order(
            &sender,
            idx,
            PendingKind::Close,
            -current.signum(),
            current.abs(),
            pos_id,
        )
        .await?;
        let deadline = now_ms() + st.order_timeout_ms;
        while st.pending.is_some() {
            ensure!(now_ms() < deadline, "timeout zamknięcia pozycji {pos_id:?}");
            let ev = tokio::time::timeout(Duration::from_secs(5), session.next_event())
                .await
                .context("brak zdarzeń przy spłaszczaniu")??;
            match ev {
                Event::ExecutionEvent(e) => st.on_exec(&e)?,
                Event::OrderError(e) => st.on_order_error(&e)?,
                _ => {}
            }
        }
        ensure!(
            st.agents[idx].position_units == 0.0,
            "pozycja agenta {} nie zamknięta",
            st.agents[idx].name
        );
    }
    info!("wszystkie pozycje live zamknięte");
    Ok(())
}

// -------------------------------- reconcile ---------------------------------

/// Wyjaśnia niepewne zlecenia z audytu historią zleceń konta (odpowiednik
/// FIX 35=H): każde znalezione dostaje outcome wg statusu serwera, każde
/// nieznane — outcome "unknown" (nigdy nie dotarło). Na końcu wypisuje
/// otwarte pozycje konta.
async fn reconcile(cfg: Cfg) -> Result<()> {
    let audit = Audit::open(&cfg.runner.audit_path)?;
    let unresolved = safety::unresolved_intents(&audit.read());
    let conn = connect_session(&cfg).await?;
    let mut session = conn.session;
    let account_id = conn.account_id;

    if unresolved.is_empty() {
        println!("audyt czysty: brak niepewnych zleceń");
    } else {
        let from = unresolved.iter().map(|u| u.ts_ms).min().unwrap_or(0) - 3_600_000;
        let orders = session.order_list(account_id, from.max(0), now_ms() + 60_000).await?;
        println!("historia zleceń: {} wpisów", orders.len());
        for u in &unresolved {
            let found = orders
                .iter()
                .find(|o| o.client_order_id.as_deref() == Some(u.cl_ord_id.as_str()));
            match found {
                Some(o) => {
                    let status = match o.order_status {
                        s if s == ProtoOaOrderStatus::OrderStatusFilled as i32 => "filled",
                        s if s == ProtoOaOrderStatus::OrderStatusRejected as i32 => "rejected",
                        s if s == ProtoOaOrderStatus::OrderStatusExpired as i32 => "expired",
                        s if s == ProtoOaOrderStatus::OrderStatusCancelled as i32 => "cancelled",
                        _ => "accepted",
                    };
                    println!(
                        "  {} → {status} (vol {} px {:?} pos {:?})",
                        u.cl_ord_id, o.executed_volume.unwrap_or(0), o.execution_price, o.position_id
                    );
                    if safety::is_terminal(status) {
                        audit.append(json!({
                            "event": "outcome", "cl_ord_id": u.cl_ord_id,
                            "status": status, "pos_id": o.position_id,
                            "note": "reconcile: order_list",
                        }))?;
                    } else {
                        println!("    UWAGA: zlecenie wciąż nieterminalne na serwerze");
                    }
                }
                None => {
                    println!("  {} → serwer nie zna zlecenia — uznaję za NIEwysłane", u.cl_ord_id);
                    audit.append(json!({
                        "event": "outcome", "cl_ord_id": u.cl_ord_id,
                        "status": "unknown", "note": "reconcile: brak w order_list",
                    }))?;
                }
            }
        }
    }

    let rec = session.reconcile(account_id).await?;
    println!("== otwarte pozycje konta ({}) ==", rec.position.len());
    for pos in &rec.position {
        let td = &pos.trade_data;
        println!(
            "  pos {} symbol {} vol {} side {} label {:?} px {:?}",
            pos.position_id, td.symbol_id, td.volume, td.trade_side, td.label, pos.price
        );
    }
    Ok(())
}

// ---------------------------------- main ------------------------------------

fn usage() -> ! {
    eprintln!(
        "użycie: runner <config.toml> <run|reconcile> [opcje]\n\
         \n  run [--duration-min N] [--paper-only] [--no-flatten]\n  reconcile"
    );
    std::process::exit(2);
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "info".into()),
        )
        .init();
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.len() < 2 {
        usage();
    }
    let cfg: Cfg = toml::from_str(
        &std::fs::read_to_string(&args[0])
            .with_context(|| format!("brak configu: {}", args[0]))?,
    )
    .context("parsowanie configu")?;
    match args[1].as_str() {
        "run" => run(cfg, &args[2..]).await,
        "reconcile" => reconcile(cfg).await,
        _ => usage(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn config_minimalny_dostaje_domyslne_sekcje() {
        let cfg: Cfg = toml::from_str(
            r#"
source = "fix"
host = "demo.ctraderapi.com"
port = 5035
access_token = "t"
ctid_trader_account_id = 4249985

[fix]
host = "demo-uk-eqx-01.p.c-trader.com"
"#,
        )
        .unwrap();
        assert_eq!(cfg.runner.symbol, "XAUUSD");
        assert_eq!(cfg.runner.qty, 1.0);
        assert_eq!(cfg.trader.max_daily_orders, 500);
        assert_eq!(cfg.runner.order_timeout_s, 20);
    }

    #[test]
    fn config_sekcja_runner_nadpisuje() {
        let cfg: Cfg = toml::from_str(
            r#"
host = "demo.ctraderapi.com"

[runner]
symbol = "EURUSD"
qty = 0.5
report_interval_min = 5
"#,
        )
        .unwrap();
        assert_eq!(cfg.runner.symbol, "EURUSD");
        assert_eq!(cfg.runner.qty, 0.5);
        assert_eq!(cfg.runner.report_interval_min, 5);
        assert_eq!(cfg.runner.enter_bp, 5.0, "reszta z domyślnych");
    }

    #[test]
    fn zestaw_agentow_ma_live_i_kontrole() {
        let r = RunnerSection::default();
        let agents = build_agents(&r, false);
        let live: Vec<_> = agents.iter().filter(|a| a.mode == Mode::Live).collect();
        assert_eq!(live.len(), 2, "dwóch agentów live");
        assert_eq!(agents.len(), 7, "2 live + 2 bliźniaki + 3 losowe");
        let paper_only = build_agents(&r, true);
        assert!(
            paper_only.iter().all(|a| a.mode == Mode::Paper),
            "--paper-only degraduje wszystkich do papieru"
        );
    }
}
