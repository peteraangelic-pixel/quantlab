//! runner — agenci NA ŻYWO na koncie demo przez cTrader Open API
//! (kanoniczny silnik wykonawczy wg DECISIONS.md; FIX TRADE zostaje
//! harnessem testowym w crates/trader).
//!
//! Kontrakt bezpieczeństwa (dziedziczony z crates/trader):
//! - ALLOWLISTA: host demo.ctraderapi.com, konto demo (is_live != true)
//!   oraz login z safety::ALLOWED_LOGINS; ctidTraderAccountId zawsze przez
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
mod llm;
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
    /// Symbol pozycji slotu (tryb llm). 0 = główny symbol sesji (trend).
    symbol_id: i64,
    symbol: String,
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
            symbol_id: 0,
            symbol: symbol.to_string(),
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
    /// Notowania wszystkich subskrybowanych symboli (tryb llm).
    quotes: std::collections::HashMap<i64, (f64, f64)>,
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
                        let (b, k) = if a.symbol_id != 0 {
                            self.quotes.get(&a.symbol_id).copied().unwrap_or((0.0, 0.0))
                        } else {
                            (self.last_bid, self.last_ask)
                        };
                        let mid = (b + k) / 2.0;
                        let unreal = if a.position_units != 0.0 && mid > 0.0 {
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
                    "symbol": a.symbol,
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

    fn open_gate(&mut self, symbol: &str, qty: f64) -> Result<()> {
        ensure!(
            !self.halt_opens,
            "otwarcia zatrzymane: {}",
            self.halt_reason
        );
        safety::ensure_no_kill_switch()?;
        safety::check_qty(symbol, qty)?;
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
        let slot_symbol_id = self.agents[agent_idx].symbol_id;
        let order_symbol_id = if slot_symbol_id != 0 {
            slot_symbol_id
        } else {
            self.symbol_id
        };
        let agent = &self.agents[agent_idx].name;
        self.audit.append(json!({
            "event": "intent",
            "agent": agent,
            "cl_ord_id": cl_ord_id,
            "kind": if kind == PendingKind::Open { "open" } else { "close" },
            "symbol_id": order_symbol_id,
            "symbol": self.agents[agent_idx].symbol,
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
                    symbol_id: order_symbol_id,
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
            // Sufit wolumenu MUSI być liczony dla symbolu tego agenta, nie
            // dla symbolu runnera: rozpiętość limitów jest ogromna (BTCUSD
            // 0.5 vs XRPUSD 30 000), a agent może mieć własny symbol.
            let sym = self.agents[idx].symbol.clone();
            if let Err(e) = self.open_gate(&sym, target.abs()) {
                // Bramka odmawia — to nie błąd sesji; logujemy i jedziemy.
                info!("odmowa otwarcia ({}): {e:#}", self.agents[idx].name);
                return Ok(());
            }
            self.send_order(
                sender,
                idx,
                PendingKind::Open,
                target.signum(),
                target.abs(),
                None,
            )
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
        // Notowania wszystkich subskrybowanych symboli (tryb llm).
        let q = self.quotes.entry(spot.symbol_id).or_insert((0.0, 0.0));
        if let Some(b) = spot.bid {
            q.0 = b as f64 / PRICE_SCALE;
        }
        if let Some(a) = spot.ask {
            q.1 = a as f64 / PRICE_SCALE;
        }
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
                warn!(
                    "exec bez oczekującego zlecenia (cl={cl}, typ={})",
                    e.execution_type
                );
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
            let (agent_idx, kind, side_sign, filled, cl_ord_id) = (
                p.agent_idx,
                p.kind,
                p.side_sign,
                p.filled_volume,
                p.cl_ord_id.clone(),
            );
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
                    let gross = cpd
                        .map(|c| money(Some(c.gross_profit), digits))
                        .unwrap_or(0.0);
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
            warn!(
                "ORDER_ERROR bez oczekującego zlecenia: {} {:?}",
                e.error_code, e.description
            );
            return Ok(());
        };
        let cl_ord_id = p.cl_ord_id.clone();
        self.pending = None;
        warn!(
            "zlecenie {cl_ord_id} odrzucone: {} {:?}",
            e.error_code, e.description
        );
        self.audit.append(json!({
            "event": "outcome", "cl_ord_id": cl_ord_id, "status": "rejected",
            "error_code": e.error_code, "note": e.description,
        }))?;
        Ok(())
    }

    /// Timeout zlecenia w locie = stan NIEPEWNY: audyt, stop otwarć,
    /// agent zamrożony do rekonsyliacji. NIE ponawiamy.
    fn check_pending_timeout(&mut self) -> Result<()> {
        let Some(p) = &self.pending else {
            return Ok(());
        };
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

/// Auth bez subskrypcji: connect → app_auth → discovery ctid (token →
/// lista kont → dopasowanie po traderLogin LUB ctid, tylko demo) →
/// allowlista → account_auth.
async fn connect_auth(cfg: &Cfg) -> Result<(CTraderSession, i64)> {
    let host = cfg.host.as_deref().context("brak `host` w configu")?;
    safety::check_host(host)?;
    let port = cfg.port.context("brak `port`")?;
    let client_id = cfg.client_id.as_deref().context("brak `client_id`")?;
    let client_secret = cfg
        .client_secret
        .as_deref()
        .context("brak `client_secret`")?;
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
        if (login == cfg_id || a.ctid_trader_account_id as i64 == cfg_id) && a.is_live != Some(true)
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
    Ok((session, ctid))
}

/// Łączy, autoryzuje i subskrybuje spoty głównego symbolu.
async fn connect_session(cfg: &Cfg) -> Result<Connected> {
    let (mut session, ctid) = connect_auth(cfg).await?;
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
        quotes: Default::default(),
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
        duration_min
            .map(|d| format!(", czas {d} min"))
            .unwrap_or_default()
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
    println!(
        "=== KONIEC SESJI ({session_min} min, {} ticków) ===",
        st.ticks
    );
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
async fn reconcile(cfg: Cfg, args: &[String]) -> Result<()> {
    let audit_path: String = arg_val(args, "--audit", cfg.runner.audit_path.clone())?;
    let audit = Audit::open(&audit_path)?;
    let unresolved = safety::unresolved_intents(&audit.read());
    let conn = connect_session(&cfg).await?;
    let mut session = conn.session;
    let account_id = conn.account_id;

    if unresolved.is_empty() {
        println!("audyt czysty: brak niepewnych zleceń");
    } else {
        let from = unresolved.iter().map(|u| u.ts_ms).min().unwrap_or(0) - 3_600_000;
        let orders = session
            .order_list(account_id, from.max(0), now_ms() + 60_000)
            .await?;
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
                        u.cl_ord_id,
                        o.executed_volume.unwrap_or(0),
                        o.execution_price,
                        o.position_id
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
                    println!(
                        "  {} → serwer nie zna zlecenia — uznaję za NIEwysłane",
                        u.cl_ord_id
                    );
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

// -------------------------------- arena LLM ---------------------------------

/// Strategia pusta — sloty areny LLM nie reagują na ticki; decyzje
/// przychodzą z rund modelu.
struct Idle;
impl Strategy for Idle {
    fn on_tick(&mut self, _ts: i64, _bid: f64, _ask: f64, _pos: f64) -> Option<f64> {
        None
    }
}

/// Koszyk weekendowy areny (skan 2026-07-18): USD-krypto + kros BTCEUR.
/// (nazwa, przelicznik waluty kwotowania na USD dla ksiąg kontroli).
const ARENA_UNIVERSE: &[(&str, f64)] = &[
    ("BTCUSD", 1.0),
    ("ETHUSD", 1.0),
    ("BNBUSD", 1.0),
    ("BTCEUR", 1.08),
    ("XRPUSD", 1.0),
    ("SOLUSD", 1.0),
];

#[derive(Debug)]
enum QueuedAction {
    Open { symbol_ix: usize, sign: f64 },
    Close { slot: usize },
}

fn arg_val<T: std::str::FromStr>(args: &[String], name: &str, default: T) -> Result<T>
where
    T::Err: std::fmt::Display,
{
    match args
        .iter()
        .position(|a| a == name)
        .and_then(|i| args.get(i + 1))
    {
        Some(v) => v
            .parse()
            .map_err(|e| anyhow::anyhow!("{name}: niepoprawna wartość ({e})")),
        None => Ok(default),
    }
}

/// Arena LLM: model DECYDUJE o pozycjach live na koszyku krypto — patrz
/// nagłówek llm.rs (autoryzowany eksperyment, kontrakt bezpieczeństwa
/// runnera w mocy). Kontrole losowe decydują w tych samych rundach.
#[allow(clippy::too_many_lines)]
async fn run_llm(cfg: Cfg, args: &[String]) -> Result<()> {
    let model: String = arg_val(args, "--model", String::new())?;
    ensure!(!model.is_empty(), "arena wymaga --model <id z /v1/models>");
    let duration_min: i64 = arg_val(args, "--duration-min", 25)?;
    let max_pos: usize = arg_val(args, "--max-pos", 20)?;
    let notional_usd: f64 = arg_val(args, "--notional-usd", 1000.0)?;
    let interval_s: i64 = arg_val(args, "--interval-s", 25)?;
    let audit_path: String = arg_val(args, "--audit", "data/llm_arena_audit.jsonl".to_string())?;
    let stats_path: String = arg_val(args, "--stats", "data/llm_arena_stats.jsonl".to_string())?;

    let audit = Audit::open(&audit_path)?;
    let audit_text = audit.read();
    let unresolved = safety::unresolved_intents(&audit_text);
    ensure!(
        unresolved.is_empty(),
        "w audycie {} niepewnych zleceń — najpierw: runner <config> reconcile --audit {audit_path}",
        unresolved.len()
    );

    // Sloty live + kontrole losowe (decydują w tych samych rundach).
    let mut slots: Vec<AgentSlot> = (0..max_pos)
        .map(|i| {
            AgentSlot::new(
                &format!("llm_slot_{i:02}"),
                Mode::Live,
                Box::new(Idle),
                "LLM",
            )
        })
        .collect();
    for s in &mut slots {
        s.symbol = String::new();
    }
    let mut controls: Vec<llm::RoundControl> = (1..=3u64)
        .map(|seed| llm::RoundControl::new(&format!("random_ctl_{seed}"), seed))
        .collect();

    let mut st = LiveState {
        account_id: 0,
        symbol_id: 0,
        symbol: cfg.runner.symbol.clone(),
        audit,
        agents: std::mem::take(&mut slots),
        pending: None,
        halt_opens: false,
        halt_reason: String::new(),
        daily_intents: safety::intents_on_day(&audit_text, &safety::today_utc()),
        daily_day: safety::today_utc(),
        open_positions: 0,
        unit_guard_done: false,
        last_bid: 0.0,
        last_ask: 0.0,
        quotes: Default::default(),
        ticks: 0,
        max_open_positions: cfg.trader.max_open_positions.max(max_pos),
        // Arena: wiele modeli dziennie na wspólnym audycie — limit szerszy
        // niż w trybie trend (demo = poligon, decyzja użytkownika).
        max_daily_orders: cfg.trader.max_daily_orders.max(2000),
        order_timeout_ms: cfg.runner.order_timeout_s * 1000,
        session_start_ms: now_ms(),
    };

    let mut universe: Vec<llm::ArenaSymbol> = Vec::new();
    let mut history: std::collections::HashMap<i64, Vec<(i64, f64)>> = Default::default();
    let mut queue: std::collections::VecDeque<QueuedAction> = Default::default();
    let mut decision_task: Option<tokio::task::JoinHandle<Result<String>>> = None;
    let mut next_round_ms = 0i64;
    let (mut rounds, mut ok_rounds, mut invalid_rounds, mut error_rounds) =
        (0u32, 0u32, 0u32, 0u32);
    let mut action_counts: std::collections::HashMap<String, u32> = Default::default();
    let deadline = now_ms() + duration_min * 60_000;
    let mut last_sample_ms = 0i64;
    let mut next_stats_ms = now_ms() + 300_000;
    let mut reconnects = 0u32;

    info!(
        "ARENA LLM: model {model}, {} slotów, notional ~{notional_usd} USD/pozycję, \
         runda co >= {interval_s} s, czas {duration_min} min",
        st.agents.len()
    );

    'outer: loop {
        let (mut session, ctid) = match connect_auth(&cfg).await {
            Ok(x) => x,
            Err(e) => {
                reconnects += 1;
                ensure!(
                    reconnects <= 10,
                    "połączenie nieosiągalne po 10 próbach: {e:#}"
                );
                warn!("łączenie nieudane ({e:#}) — próba {reconnects}/10 za 5 s");
                tokio::time::sleep(Duration::from_secs(5)).await;
                continue;
            }
        };
        st.account_id = ctid;

        // Uniwersum: id z listy symboli + min_volume z detali (raz).
        let symbols = session.symbols_list(ctid).await?;
        if universe.is_empty() {
            let mut ids = Vec::new();
            for (name, quote_usd) in ARENA_UNIVERSE {
                let id = symbols
                    .iter()
                    .find(|s| s.symbol_name.as_deref() == Some(*name))
                    .map(|s| s.symbol_id)
                    .with_context(|| format!("symbol {name} nieznany u brokera"))?;
                ids.push(id);
                universe.push(llm::ArenaSymbol {
                    id,
                    name: name.to_string(),
                    qty: 0.0, // ustalimy z pierwszych notowań
                    quote_usd: *quote_usd,
                });
            }
            let details = session.symbols_by_id(ctid, ids).await?;
            for d in &details {
                if let Some(u) = universe.iter_mut().find(|u| u.id == d.symbol_id) {
                    // qty policzymy przy pierwszej rundzie; tu tylko minimum.
                    u.qty = d.min_volume.unwrap_or(1) as f64 / 100.0;
                }
            }
        }
        // Główny symbol sesji (dla stats/last_bid) = pierwszy z koszyka.
        st.symbol_id = universe[0].id;
        st.symbol = universe[0].name.clone();
        session
            .subscribe_spots(ctid, universe.iter().map(|u| u.id).collect())
            .await?;
        info!(
            "subskrypcja koszyka: {:?}",
            universe.iter().map(|u| &u.name).collect::<Vec<_>>()
        );

        let sender = session.sender();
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

        let mut ticker = tokio::time::interval(Duration::from_millis(500));
        let disconnect_reason: String;
        loop {
            tokio::select! {
                ev = session.next_event() => match ev {
                    Ok(Event::Spot(s)) => st.on_spot(&sender, &s).await?,
                    Ok(Event::ExecutionEvent(e)) => st.on_exec(&e)?,
                    Ok(Event::OrderError(e)) => st.on_order_error(&e)?,
                    Ok(Event::Error(e)) => error!("błąd serwera {}: {:?}", e.error_code, e.description),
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

                    // Próbki historii cen do promptu (co 30 s, ring 20).
                    if now - last_sample_ms >= 30_000 {
                        last_sample_ms = now;
                        for u in &universe {
                            if let Some(&(b, a)) = st.quotes.get(&u.id) {
                                if b > 0.0 {
                                    let h = history.entry(u.id).or_default();
                                    h.push((now, (b + a) / 2.0));
                                    if h.len() > 20 { h.remove(0); }
                                }
                            }
                        }
                    }

                    // Wykonanie zakolejkowanych akcji (jedno zlecenie w locie).
                    if st.pending.is_none() {
                        if let Some(action) = queue.pop_front() {
                            apply_action(&mut st, &sender, &universe, action).await?;
                        }
                    }

                    // Nowa runda decyzyjna: brak taska, brak zaległych akcji.
                    let quotes_ready = universe.iter().all(|u|
                        st.quotes.get(&u.id).map(|q| q.0 > 0.0).unwrap_or(false));
                    if decision_task.is_none() && queue.is_empty() && st.pending.is_none()
                        && now >= next_round_ms && quotes_ready && now < deadline
                    {
                        // Wolumeny wg bieżących cen (cel: notional_usd).
                        for u in &mut universe {
                            let (b, a) = st.quotes[&u.id];
                            let min_cents = (u.qty * 100.0).round().max(1.0) as i64;
                            u.qty = llm::qty_for_notional(
                                notional_usd, (b + a) / 2.0, u.quote_usd, min_cents);
                        }
                        let positions: Vec<llm::PromptPosition> = st.agents.iter().enumerate()
                            .filter(|(_, a)| a.position_units != 0.0)
                            .map(|(i, a)| {
                                let (b, k) = st.quotes.get(&a.symbol_id).copied().unwrap_or((0.0, 0.0));
                                let mid = (b + k) / 2.0;
                                llm::PromptPosition {
                                    slot: i,
                                    symbol: a.symbol.clone(),
                                    side: if a.position_units > 0.0 { "LONG" } else { "SHORT" },
                                    qty: a.position_units.abs(),
                                    entry: a.entry_price,
                                    upnl_usd: if mid > 0.0 { (mid - a.entry_price) * a.position_units } else { 0.0 },
                                }
                            })
                            .collect();
                        let realized: f64 = st.agents.iter().map(|a| a.realized_net_usd).sum();
                        let free = st.agents.iter().filter(|a| a.position_units == 0.0 && !a.halted).count();
                        let hist_rel: std::collections::HashMap<i64, Vec<(i64, f64)>> = history.iter()
                            .map(|(k, v)| (*k, v.iter().map(|(t, m)| (t - now, *m)).collect()))
                            .collect();
                        let (system, user) = llm::build_prompt(
                            &universe, &hist_rel, &st.quotes, &positions,
                            realized, (deadline - now) / 60_000, free);
                        let (url, mdl) = (cfg.runner.llm_base_url.clone(), model.clone());
                        decision_task = Some(tokio::spawn(async move {
                            tokio::task::spawn_blocking(move || {
                                report::llm_decide(&url, &mdl, &system, &user)
                            }).await?
                        }));
                    }

                    // Odbiór odpowiedzi modelu.
                    if decision_task.as_ref().map(|t| t.is_finished()).unwrap_or(false) {
                        let task = decision_task.take().unwrap();
                        rounds += 1;
                        next_round_ms = now + interval_s * 1000;
                        let outcome = task.await;
                        let parsed = match &outcome {
                            Ok(Ok(text)) => llm::parse_decisions(text)
                                .map_err(|e| format!("{e:#}"))
                                .map(|d| (d, text.clone())),
                            Ok(Err(e)) => Err(format!("wywołanie LLM: {e:#}")),
                            Err(e) => Err(format!("task: {e}")),
                        };
                        match parsed {
                            Ok((decisions, raw)) => {
                                ok_rounds += 1;
                                for decision in &decisions {
                                    let label = match decision {
                                        llm::Decision::OpenLong(_) => "open_long",
                                        llm::Decision::OpenShort(_) => "open_short",
                                        llm::Decision::Close(_) => "close",
                                        llm::Decision::CloseAll => "close_all",
                                        llm::Decision::Hold => "hold",
                                    };
                                    *action_counts.entry(label.into()).or_default() += 1;
                                }
                                info!("runda {rounds}: {decisions:?}");
                                st.audit.append(json!({
                                    "event": "llm_decision", "model": model, "round": rounds,
                                    "decision": format!("{decisions:?}"),
                                    "raw_tail": raw.chars().rev().take(200).collect::<String>()
                                        .chars().rev().collect::<String>(),
                                }))?;
                                let before = queue.len();
                                for decision in decisions {
                                    enqueue_decision(&mut queue, &st, &universe, decision);
                                }
                                // Kontrole wykonują TYLE SAMO akcji obrotowych,
                                // ile model faktycznie zakolejkował (hold = 0).
                                let k = queue.len() - before;
                                for c in &mut controls {
                                    c.act_n(&universe, &st.quotes, max_pos, k);
                                }
                            }
                            Err(e) => {
                                if outcome.is_ok() && matches!(&outcome, Ok(Ok(_))) {
                                    invalid_rounds += 1;
                                    warn!("runda {rounds}: odpowiedź bez decyzji ({e})");
                                } else {
                                    error_rounds += 1;
                                    warn!("runda {rounds}: {e}");
                                }
                                st.audit.append(json!({
                                    "event": "llm_round_failed", "model": model,
                                    "round": rounds, "error": e,
                                }))?;
                            }
                        }
                    }

                    if now >= next_stats_ms {
                        next_stats_ms = now + 300_000;
                        let ctl: Vec<Value> = controls.iter().map(|c| json!({
                            "name": c.name, "net_usd": c.equity_usd(&universe, &st.quotes),
                            "trades": c.trades(), "open": c.open.len(),
                        })).collect();
                        let snap = json!({
                            "kind": "llm_arena_stats", "model": model,
                            "rounds": rounds, "ok": ok_rounds,
                            "invalid": invalid_rounds, "errors": error_rounds,
                            "stats": st.stats(), "controls": ctl,
                        });
                        report::append_jsonl(&stats_path, snap)?;
                        let llm_net: f64 = st.agents.iter().map(|a| a.realized_net_usd).sum();
                        info!("arena: rundy {rounds} (ok {ok_rounds}), zrealizowane LLM {llm_net:+.2} USD");
                    }
                    if now >= deadline && decision_task.is_none() && queue.is_empty()
                        && st.pending.is_none()
                    {
                        info!("upłynął czas areny");
                        hb_task.abort();
                        break 'outer;
                    }
                },
                _ = tokio::signal::ctrl_c() => {
                    info!("Ctrl+C — kończę arenę");
                    hb_task.abort();
                    break 'outer;
                }
            }
        }
        hb_task.abort();
        if let Some(p) = st.pending.take() {
            st.halt_opens = true;
            st.halt_reason = format!("rozłączenie z zleceniem {} w locie", p.cl_ord_id);
            st.agents[p.agent_idx].halted = true;
            st.audit.append(json!({
                "event": "uncertain", "cl_ord_id": p.cl_ord_id,
                "note": format!("rozłączenie: {disconnect_reason}"),
            }))?;
        }
        if let Some(t) = decision_task.take() {
            t.abort();
        }
        reconnects += 1;
        ensure!(
            reconnects <= 10,
            "sesja zrywana zbyt często ({disconnect_reason})"
        );
        warn!("rozłączono ({disconnect_reason}) — reconnect {reconnects}/10 za 5 s");
        tokio::time::sleep(Duration::from_secs(5)).await;
    }

    if let Err(e) = flatten(&cfg, &mut st).await {
        error!("spłaszczanie nieudane: {e:#} — uruchom: runner <config> reconcile --audit {audit_path}");
    }

    let llm_net: f64 = st.agents.iter().map(|a| a.realized_net_usd).sum();
    let llm_trades: u32 = st.agents.iter().map(|a| a.round_trips * 2).sum();
    let ctl_summary: Vec<Value> = controls
        .iter()
        .map(|c| {
            json!({
                "name": c.name, "net_usd": c.equity_usd(&universe, &st.quotes),
                "trades": c.trades(), "open_at_end": c.open.len(),
            })
        })
        .collect();
    let session_min = (now_ms() - st.session_start_ms) / 60_000;
    let entry = json!({
        "kind": "llm_arena_session",
        "model": model,
        "duration_min": session_min,
        "universe": universe.iter().map(|u| u.name.clone()).collect::<Vec<_>>(),
        "notional_usd": notional_usd,
        "max_pos": max_pos,
        "rounds": rounds, "ok": ok_rounds, "invalid": invalid_rounds, "errors": error_rounds,
        "actions": action_counts,
        "llm_net_usd": llm_net,
        "llm_trades": llm_trades,
        "controls": ctl_summary,
        "halt_opens": st.halt_opens,
        "halt_reason": st.halt_reason,
    });
    report::append_jsonl(&cfg.runner.experiments_path, entry.clone())?;
    println!("=== ARENA {model}: {session_min} min ===");
    println!(
        "rundy {rounds} (ok {ok_rounds}, nieważne {invalid_rounds}, błędy {error_rounds}), \
         transakcje {llm_trades}, LLM net {llm_net:+.2} USD"
    );
    for c in &controls {
        println!(
            "  kontrola {}: net {:+.2} USD ({} transakcji)",
            c.name,
            c.equity_usd(&universe, &st.quotes),
            c.trades()
        );
    }
    if st.halt_opens {
        println!(
            "UWAGA: halt otwarć: {} — reconcile --audit {audit_path}",
            st.halt_reason
        );
    }
    Ok(())
}

/// Mapuje decyzję modelu na kolejkę zleceń (walidacja legalności tu,
/// wykonanie w pętli przy wolnym slocie wysyłkowym).
fn enqueue_decision(
    queue: &mut std::collections::VecDeque<QueuedAction>,
    st: &LiveState,
    universe: &[llm::ArenaSymbol],
    decision: llm::Decision,
) {
    match decision {
        llm::Decision::OpenLong(sym) => {
            if let Some(ix) = universe.iter().position(|u| u.name == sym) {
                queue.push_back(QueuedAction::Open {
                    symbol_ix: ix,
                    sign: 1.0,
                });
            } else {
                warn!("model wskazał symbol spoza koszyka: {sym}");
            }
        }
        llm::Decision::OpenShort(sym) => {
            if let Some(ix) = universe.iter().position(|u| u.name == sym) {
                queue.push_back(QueuedAction::Open {
                    symbol_ix: ix,
                    sign: -1.0,
                });
            } else {
                warn!("model wskazał symbol spoza koszyka: {sym}");
            }
        }
        llm::Decision::Close(slot) => {
            if slot < st.agents.len() && st.agents[slot].position_units != 0.0 {
                queue.push_back(QueuedAction::Close { slot });
            } else {
                warn!("model zamyka nieistniejącą pozycję: slot {slot}");
            }
        }
        llm::Decision::CloseAll => {
            for (i, a) in st.agents.iter().enumerate() {
                if a.position_units != 0.0 {
                    queue.push_back(QueuedAction::Close { slot: i });
                }
            }
        }
        llm::Decision::Hold => {}
    }
}

/// Wykonuje jedną zakolejkowaną akcję (wołane, gdy nic nie jest w locie).
async fn apply_action(
    st: &mut LiveState,
    sender: &FrameSender,
    universe: &[llm::ArenaSymbol],
    action: QueuedAction,
) -> Result<()> {
    match action {
        QueuedAction::Open { symbol_ix, sign } => {
            let u = &universe[symbol_ix];
            let Some(idx) = st
                .agents
                .iter()
                .position(|a| a.position_units == 0.0 && !a.halted)
            else {
                info!("brak wolnych slotów — pomijam otwarcie {}", u.name);
                return Ok(());
            };
            let (name, qty) = (u.name.clone(), u.qty);
            if let Err(e) = st.open_gate(&name, qty) {
                info!("odmowa otwarcia {name}: {e:#}");
                return Ok(());
            }
            st.agents[idx].symbol = name;
            st.agents[idx].symbol_id = u.id;
            st.send_order(sender, idx, PendingKind::Open, sign, qty, None)
                .await
        }
        QueuedAction::Close { slot } => {
            let current = st.agents[slot].position_units;
            if current == 0.0 {
                return Ok(()); // wyścig: pozycja już zamknięta
            }
            let pos_id = st.agents[slot].position_id;
            st.send_order(
                sender,
                slot,
                PendingKind::Close,
                -current.signum(),
                current.abs(),
                pos_id,
            )
            .await
        }
    }
}

// ---------------------------------- scan ------------------------------------

/// Kandydaci na symbole weekendowe: nazwy zawierające ticker krypto.
const CRYPTO_TOKENS: &[&str] = &[
    "BTC", "ETH", "XRP", "LTC", "SOL", "ADA", "DOGE", "DOT", "BCH", "LINK", "XLM", "TRX", "BNB",
    "AVAX", "MATIC", "SHIB", "UNI", "EOS", "ETC", "NEO", "XMR", "DASH", "ZEC", "ATOM", "ALGO",
    "FIL", "NEAR", "APT", "ARB", "OP", "TON", "SUI", "PEPE",
];

fn is_crypto_candidate(name: &str) -> bool {
    let up = name.to_uppercase();
    CRYPTO_TOKENS.iter().any(|t| up.starts_with(t))
}

/// Skan weekendowy: które symbole faktycznie streamują TERAZ i z jakim
/// spreadem. Wypisuje saldo konta, potem tabelę kandydatów po `listen_s`
/// sekundach nasłuchu (ticki, mid, mediana spreadu w bp, min/step volume).
async fn scan(cfg: Cfg, args: &[String]) -> Result<()> {
    let listen_s: u64 = args
        .iter()
        .position(|a| a == "--listen-s")
        .and_then(|i| args.get(i + 1))
        .map(|v| v.parse())
        .transpose()
        .context("--listen-s wymaga liczby sekund")?
        .unwrap_or(75);

    let (mut session, ctid) = connect_auth(&cfg).await?;
    let trader = session.trader(ctid).await?;
    let digits = 2; // saldo w centach waluty depozytowej
    println!(
        "konto: saldo {:.2}, dźwignia 1:{}",
        trader.balance as f64 / 10f64.powi(digits),
        trader.leverage_in_cents.unwrap_or(0) / 100
    );

    let symbols = session.symbols_list(ctid).await?;
    let mut cand: Vec<(i64, String)> = symbols
        .iter()
        .filter(|s| s.enabled != Some(false))
        .filter_map(|s| {
            s.symbol_name
                .as_deref()
                .filter(|n| is_crypto_candidate(n))
                .map(|n| (s.symbol_id, n.to_string()))
        })
        .collect();
    cand.sort_by(|a, b| a.1.cmp(&b.1));
    println!(
        "kandydatów krypto: {} (z {} symboli)",
        cand.len(),
        symbols.len()
    );

    let ids: Vec<i64> = cand.iter().map(|c| c.0).collect();
    let details = session.symbols_by_id(ctid, ids.clone()).await?;
    let mut minvol: std::collections::HashMap<i64, (i64, i64)> = Default::default();
    for d in &details {
        minvol.insert(
            d.symbol_id,
            (d.min_volume.unwrap_or(0), d.step_volume.unwrap_or(0)),
        );
    }

    session.subscribe_spots(ctid, ids).await?;
    let mut stats: std::collections::HashMap<i64, (u64, f64, f64, Vec<f64>)> = Default::default();
    let deadline = now_ms() + (listen_s as i64) * 1000;
    println!("nasłuch {listen_s} s…");
    while now_ms() < deadline {
        let ev = tokio::time::timeout(Duration::from_secs(5), session.next_event()).await;
        let Ok(Ok(ev)) = ev else { continue };
        if let Event::Spot(s) = ev {
            let e = stats
                .entry(s.symbol_id)
                .or_insert((0, 0.0, 0.0, Vec::new()));
            if let Some(b) = s.bid {
                e.1 = b as f64 / PRICE_SCALE;
            }
            if let Some(a) = s.ask {
                e.2 = a as f64 / PRICE_SCALE;
            }
            if e.1 > 0.0 && e.2 > 0.0 {
                e.0 += 1;
                let mid = (e.1 + e.2) / 2.0;
                e.3.push((e.2 - e.1) / mid * 10_000.0);
            }
        }
    }

    let mut rows: Vec<(String, i64, u64, f64, f64, i64, i64)> = Vec::new();
    for (id, name) in &cand {
        let Some((ticks, bid, ask, spreads)) = stats.get(id) else {
            continue;
        };
        if *ticks == 0 {
            continue;
        }
        let mut sp = spreads.clone();
        sp.sort_by(|a, b| a.total_cmp(b));
        let med = sp[sp.len() / 2];
        let (mv, sv) = minvol.get(id).copied().unwrap_or((0, 0));
        rows.push((name.clone(), *id, *ticks, (bid + ask) / 2.0, med, mv, sv));
    }
    rows.sort_by_key(|r| std::cmp::Reverse(r.2)); // najaktywniejsze symbole na górze
    println!(
        "{:<12} {:>7} {:>6} {:>14} {:>10} {:>10} {:>10}",
        "symbol", "id", "ticki", "mid", "spread_bp", "min_vol", "step_vol"
    );
    for (name, id, ticks, mid, med, mv, sv) in rows {
        println!("{name:<12} {id:>7} {ticks:>6} {mid:>14.5} {med:>10.2} {mv:>10} {sv:>10}");
    }
    Ok(())
}

// ---------------------------------- main ------------------------------------

fn usage() -> ! {
    eprintln!(
        "użycie: runner <config.toml> <run|reconcile|scan|llm> [opcje]\n\
         \n  run [--duration-min N] [--paper-only] [--no-flatten]\n  \
         reconcile [--audit plik]\n  scan [--listen-s N]\n  \
         llm --model <id> [--duration-min N] [--max-pos N] [--notional-usd F]\n      \
         [--interval-s N] [--audit plik] [--stats plik]"
    );
    std::process::exit(2);
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env().unwrap_or_else(|_| "info".into()),
        )
        .init();
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.len() < 2 {
        usage();
    }
    let cfg: Cfg = toml::from_str(
        &std::fs::read_to_string(&args[0]).with_context(|| format!("brak configu: {}", args[0]))?,
    )
    .context("parsowanie configu")?;
    match args[1].as_str() {
        "run" => run(cfg, &args[2..]).await,
        "reconcile" => reconcile(cfg, &args[2..]).await,
        "scan" => scan(cfg, &args[2..]).await,
        "llm" => run_llm(cfg, &args[2..]).await,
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

    /// Minimalny stan do testów bramki — bez sesji i sieci.
    fn state_do_bramki(runner_symbol: &str, agent_symbol: &str) -> LiveState {
        let audit_path = std::env::temp_dir().join(format!(
            "ql_test_audit_{}.jsonl",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        LiveState {
            account_id: 1,
            symbol_id: 1,
            symbol: runner_symbol.to_string(),
            audit: Audit::open(audit_path.to_str().unwrap()).unwrap(),
            agents: vec![AgentSlot::new(
                "test",
                Mode::Live,
                Box::new(TrendFollower::new(agent_symbol, TrendParams::default())),
                agent_symbol,
            )],
            pending: None,
            halt_opens: false,
            halt_reason: String::new(),
            daily_intents: 0,
            daily_day: safety::today_utc(),
            open_positions: 0,
            unit_guard_done: true,
            last_bid: 100.0,
            last_ask: 100.1,
            quotes: Default::default(),
            ticks: 0,
            max_open_positions: 50,
            max_daily_orders: 500,
            order_timeout_ms: 20_000,
            session_start_ms: now_ms(),
        }
    }

    #[test]
    fn sufit_wolumenu_liczony_dla_symbolu_agenta_nie_runnera() {
        // Agent handluje BTCUSD (sufit 0.5) w sesji runnera na XRPUSD
        // (sufit 30 000). Bramka wołana z symbolem runnera przepuściłaby
        // 5 BTC — dziesięciokrotność twardego limitu.
        let mut st = state_do_bramki("XRPUSD", "BTCUSD");
        let sym = st.agents[0].symbol.clone();
        assert!(
            st.open_gate(&sym, 5.0).is_err(),
            "5 BTC musi odbić się od sufitu 0.5"
        );
        assert!(
            st.open_gate(&sym, 0.4).is_ok(),
            "0.4 BTC mieści się w sufycie"
        );
        // Kontrola negatywna: to samo qty pod symbolem runnera przechodzi —
        // czyli test faktycznie mierzy, KTÓRY symbol trafia do bramki.
        let runner_sym = st.symbol.clone();
        assert!(st.open_gate(&runner_sym, 5.0).is_ok());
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
