"""Dashboard na żywo — „ekran" z posta (KLineChart → własny canvas).

FastAPI + WebSocket. Desk rulesze w tle (wątek), a przeglądarka dostaje
snapshot po każdej świecy. Zero zewnętrznych CDN — cały HTML/CSS/JS jest
w jednym pliku, więc działa też w sieci prywatnej / w CI jako artifact.

Uruchomienie:
    from quantlab_research.desk.dashboard import run_demo
    run_demo(port=8000)          # syntetyczny desk na żywo
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import time

import uvicorn
from fastapi import FastAPI, WebSocket
from fastapi.responses import HTMLResponse

from .bars import bars_to_frame
from .desk import Desk
from .indicators import compute_indicators
from .synthetic import generate_bars

HTML = r"""<!doctype html>
<html lang="pl"><head><meta charset="utf-8">
<title>quantlab desk — live</title>
<style>
:root{--bg:#0e1116;--panel:#161b22;--line:#21262d;--txt:#e6edf3;--dim:#8b949e;
--green:#37d67a;--red:#ff5c5c;--blue:#4ea1ff;--purple:#9b7bff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);
font:13px/1.4 -apple-system,Segoe UI,Roboto,Inter,sans-serif}
header{display:flex;align-items:center;gap:14px;padding:10px 16px;
border-bottom:1px solid var(--line);background:var(--panel);position:sticky;top:0;z-index:5}
.logo{font-weight:700;letter-spacing:.02em}
.logo span{color:var(--blue)}
.tag{color:var(--dim);font-size:12px}
.dot{width:9px;height:9px;border-radius:50%;background:var(--dim);display:inline-block}
.dot.on{background:var(--green);box-shadow:0 0 8px var(--green)}
.dot.off{background:var(--red)}
button{background:#21262d;color:var(--txt);border:1px solid #30363d;border-radius:6px;
padding:6px 10px;cursor:pointer;font-size:12px}
button.danger{border-color:#5a1f1f;color:#ff9c9c}
button:hover{background:#30363d}
.grid{display:grid;grid-template-columns:1fr 340px;gap:12px;padding:12px}
@media(max-width:1000px){.grid{grid-template-columns:1fr}}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.panel h3{margin:0 0 8px;font-size:12px;color:var(--dim);text-transform:uppercase;letter-spacing:.06em}
canvas{width:100%;display:block;background:#0b0e13;border:1px solid var(--line);border-radius:8px}
#chart{height:340px}#eq{height:120px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:8px}
.card{background:#0b0e13;border:1px solid var(--line);border-radius:8px;padding:8px 10px}
.card .k{color:var(--dim);font-size:10px;text-transform:uppercase;letter-spacing:.05em}
.card .v{font-size:16px;font-weight:600;margin-top:2px}
.pos{color:var(--green)}.neg{color:var(--red)}
table{width:100%;border-collapse:collapse;font-size:11.5px}
th,td{border-bottom:1px solid var(--line);padding:3px 6px;text-align:left;white-space:nowrap}
th{color:var(--dim);font-weight:500}
td.reason{max-width:280px;overflow:hidden;text-overflow:ellipsis}
.scroll{max-height:260px;overflow:auto}
.kv{display:flex;justify-content:space-between;padding:2px 0;border-bottom:1px dashed #21262d}
.kv:last-child{border-bottom:none}
.mono{font-variant-numeric:tabular-nums}
footer{color:var(--dim);font-size:11px;padding:8px 16px}
</style></head><body>
<header>
  <div class="logo">quantlab<span>·desk</span></div>
  <div class="tag" id="sym">—</div>
  <div class="tag" id="strat">—</div>
  <div class="tag mono" id="clock">—</div>
  <div style="flex:1"></div>
  <span class="dot" id="dot"></span>
  <button class="danger" id="kill">KILL SWITCH</button>
  <button id="resume">resume</button>
</header>

<div class="grid">
  <div>
    <div class="panel"><h3>Cena + sygnały</h3><canvas id="chart"></canvas></div>
    <div class="panel" style="margin-top:12px"><h3>Equity</h3><canvas id="eq"></canvas></div>
    <div class="panel" style="margin-top:12px"><h3>Ostatnie wypełnienia</h3>
      <div class="scroll"><table id="fills"><thead><tr>
        <th>ts</th><th>side</th><th>qty</th><th>cena</th><th>fee</th></tr></thead><tbody></tbody>
      </table></div></div>
  </div>
  <div>
    <div class="panel"><h3>Portfel</h3><div class="cards" id="wallet"></div></div>
    <div class="panel" style="margin-top:12px"><h3>Sygnał / trace</h3>
      <div id="trace"></div></div>
    <div class="panel" style="margin-top:12px"><h3>Risk guard</h3><div id="risk"></div></div>
    <div class="panel" style="margin-top:12px"><h3>Metryki</h3><div id="metrics"></div></div>
    <div class="panel" style="margin-top:12px"><h3>Decyzje</h3>
      <div class="scroll"><table id="dec"><thead><tr>
        <th>ts</th><th>sygnał</th><th>ok</th><th>risk</th><th>poz</th></tr></thead><tbody></tbody>
      </table></div></div>
  </div>
</div>
<footer>Papierowy desk · dane syntetyczne/replay · nie jest to porada inwestycyjna</footer>

<script>
window.__DESK_DATA__=null;
const $=id=>document.getElementById(id);
const state={bars:[],eq:[],dec:[],fills:[],metrics:{},risk:{},config:{}};
let ws=null,connected=false;
function connect(){
  ws=new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+'/ws');
  ws.onopen=()=>{connected=true;$('dot').className='dot on';};
  ws.onclose=()=>{connected=false;$('dot').className='dot off';setTimeout(connect,1500);};
  ws.onmessage=e=>{try{update(JSON.parse(e.data));}catch(err){console.error(err);}};
}
function update(s){
  if(s.type!=='snapshot')return;
  const d=s.data;
  state.bars=d.bars||[];state.eq=d.equity_curve||[];state.dec=d.decisions||[];
  state.fills=d.fills||[];state.metrics=d.metrics||{};state.risk=d.risk||{};
  state.config=d.config||{};state.last_price=d.last_price||0;
  $('sym').textContent=state.config.symbol+' · '+state.config.timeframe;
  $('strat').textContent='strategia: '+state.config.strategy;
  $('clock').textContent=new Date().toISOString().slice(11,19)+' UTC';
  drawChart();drawEquity();drawWallet();drawRisk();drawMetrics();drawTables();drawTrace();
}
function fmt(x,d=2){if(x===null||x===undefined||isNaN(x))return '—';return Number(x).toFixed(d);}
function cls(x){return x>0?'pos':(x<0?'neg':'');}

function drawChart(){
  const cv=$('chart');const dpr=window.devicePixelRatio||1;
  const w=cv.clientWidth,h=cv.clientHeight;cv.width=w*dpr;cv.height=h*dpr;
  const ctx=cv.getContext('2d');ctx.scale(dpr,dpr);ctx.clearRect(0,0,w,h);
  const N=Math.min(state.bars.length,180);if(N<2)return;
  const bars=state.bars.slice(-N);
  let lo=Infinity,hi=-Infinity;
  bars.forEach(b=>{lo=Math.min(lo,b.low);hi=Math.max(hi,b.high);});
  if(!isFinite(lo)||hi<=lo){lo=0;hi=1;}
  const pad=6, ph=h-pad*2, pw=w-pad*2;
  const X=i=>pad+(i+0.5)*pw/N, Y=v=>pad+(1-(v-lo)/(hi-lo))*ph;
  // siatka
  ctx.strokeStyle='#1b212b';ctx.lineWidth=1;ctx.fillStyle='#5c6672';ctx.font='10px monospace';
  for(let g=0;g<=4;g++){const v=lo+(hi-lo)*g/4,y=Y(v);
    ctx.beginPath();ctx.moveTo(pad,y);ctx.lineTo(w-pad,y);ctx.stroke();
    ctx.fillText(v.toFixed(4),4,y-2);}
  // świece
  const cw=Math.max(1,pw/N*0.7);
  bars.forEach((b,i)=>{const up=b.close>=b.open;ctx.strokeStyle=up?'#37d67a':'#ff5c5c';
    ctx.fillStyle=up?'#37d67a':'#ff5c5c';const x=X(i);
    ctx.beginPath();ctx.moveTo(x,Y(b.high));ctx.lineTo(x,Y(b.low));ctx.stroke();
    const y1=Y(Math.max(b.open,b.close)),y2=Y(Math.min(b.open,b.close));
    ctx.fillRect(x-cw/2,y1,cw,Math.max(1,y2-y1));});
  // EMA20
  const a=2/21;let ema=null;
  ctx.strokeStyle='#4ea1ff';ctx.lineWidth=1.5;ctx.beginPath();
  for(let i=0;i<bars.length;i++){
    const b=bars[i];
    if(i<19){ema=null;continue;}
    ema=(ema===null)?bars.slice(i-19,i+1).reduce((s,x)=>s+x.close,0)/20:a*b.close+(1-a)*ema;
    const x=X(i);if(i===19)ctx.moveTo(x,Y(ema));else ctx.lineTo(x,Y(ema));
  }
  ctx.stroke();
  // markery transakcji
  const ts0=bars[0].ts_ms,ts1=bars[bars.length-1].ts_ms;
  state.fills.filter(f=>f.ts_ms>=ts0).slice(-40).forEach(f=>{
    const i=Math.round((f.ts_ms-ts0)/(ts1-ts0||1)*(N-1));const x=X(Math.max(0,Math.min(N-1,i)));
    const y=Y(f.price);ctx.fillStyle=f.side==='buy'?'#37d67a':'#ff5c5c';
    ctx.beginPath();ctx.moveTo(x,y+(f.side==='buy'?10:-10));ctx.lineTo(x-4,y+(f.side==='buy'?4:-4));
    ctx.lineTo(x+4,y+(f.side==='buy'?4:-4));ctx.closePath();ctx.fill();});
  ctx.fillStyle='#8b949e';ctx.font='10px monospace';
  ctx.fillText('EMA20',w-50,12);
}
function drawEquity(){
  const cv=$('eq');const dpr=window.devicePixelRatio||1;
  const w=cv.clientWidth,h=cv.clientHeight;cv.width=w*dpr;cv.height=h*dpr;
  const ctx=cv.getContext('2d');ctx.scale(dpr,dpr);ctx.clearRect(0,0,w,h);
  if(state.eq.length<2)return;
  const eq=state.eq.map(e=>e.equity);let lo=Math.min(...eq),hi=Math.max(...eq);
  if(hi<=lo){hi=lo+1;}const pad=8,ph=h-pad*2,pw=w-pad*2;
  const X=i=>pad+i/(eq.length-1)*pw,Y=v=>pad+(1-(v-lo)/(hi-lo))*ph;
  ctx.strokeStyle='#1b212b';ctx.beginPath();ctx.moveTo(pad,Y(lo));ctx.lineTo(w-pad,Y(lo));ctx.stroke();
  const g=ctx.createLinearGradient(0,0,0,h);g.addColorStop(0,'rgba(78,161,255,.35)');g.addColorStop(1,'rgba(78,161,255,0)');
  ctx.beginPath();eq.forEach((v,i)=>i?ctx.lineTo(X(i),Y(v)):ctx.moveTo(X(i),Y(v)));
  ctx.strokeStyle='#4ea1ff';ctx.lineWidth=1.6;ctx.stroke();
  ctx.lineTo(X(eq.length-1),h);ctx.lineTo(X(0),h);ctx.closePath();ctx.fillStyle=g;ctx.fill();
}
function drawWallet(){
  const m=state.metrics;const last=state.dec.length?state.dec[state.dec.length-1]:null;
  const pos=last?last.position:0;
  const eq=last?last.equity:(m.final_equity??0);
  const base=(state.config.starting_cash??m.starting_cash??eq);
  const pnl=eq-base;
  $('wallet').innerHTML=[
    ['Equity',fmt(eq)],['PnL',`<span class="${cls(pnl)}">${fmt(pnl)}</span>`],
    ['Pozycja',`<span class="${cls(pos)}">${fmt(pos,3)}</span>`],
    ['Fills',fmt(state.fills.length,0)],['RSI',fmt(state.dec.length?state.dec[state.dec.length-1].indicators.rsi:null,1)],
    ['Cena',fmt(state.last_price||0,4)]
  ].map(([k,v])=>`<div class="card"><div class="k">${k}</div><div class="v">${v}</div></div>`).join('');
}
function drawRisk(){
  const r=state.risk||{};const L=r.limits||{};
  $('risk').innerHTML=[
    ['kill switch',r.kill_switch?'<span class="neg">ON</span>':'off'],
    ['drawdown',fmt((r.drawdown||0)*100,2)+'%'],
    ['dzienne PnL',fmt((r.daily_pnl_pct||0)*100,2)+'%'],
    ['max poz. units',fmt(L.max_position_units,2)],
    ['max dzienna strata',fmt((L.max_daily_loss_pct||0)*100,0)+'%'],
    ['max DD',fmt((L.max_drawdown_pct||0)*100,0)+'%']
  ].map(([k,v])=>`<div class="kv"><span>${k}</span><span class="mono">${v}</span></div>`).join('');
}
function drawMetrics(){
  const m=state.metrics;
  $('metrics').innerHTML=[
    ['Sharpe',fmt(m.sharpe)],['Sortino',fmt(m.sortino)],['maxDD',fmt((m.max_drawdown||0)*100,1)+'%'],
    ['win rate',fmt((m.win_rate||0)*100,1)+'%'],['expectancy',fmt(m.expectancy,5)],
    ['fees',fmt(m.total_fees)],['świece',fmt(m.n_bars,0)]
  ].map(([k,v])=>`<div class="kv"><span>${k}</span><span class="mono">${v}</span></div>`).join('');
}
function drawTrace(){
  const d=state.dec[state.dec.length-1];if(!d){$('trace').innerHTML='—';return;}
  const rows=[['cena',fmt(d.price,5)],['sygnał',d.signal_weight===null?'—':(d.signal_weight*100).toFixed(0)+'%'],
    ['reason',d.signal_reason],['risk',d.risk_reason],
    ['equity',fmt(d.equity)],['cash',fmt(d.cash)]];
  $('trace').innerHTML=rows.map(([k,v])=>`<div class="kv"><span>${k}</span><span class="mono" style="max-width:200px;overflow:hidden;text-overflow:ellipsis">${v}</span></div>`).join('');
}
function drawTables(){
  const f=state.fills.slice(-50).reverse();
  $('fills').querySelector('tbody').innerHTML=f.map(x=>
    `<tr><td>${new Date(x.ts_ms).toISOString().slice(11,19)}</td><td class="${x.side==='buy'?'pos':'neg'}">${x.side}</td><td>${fmt(x.qty,3)}</td><td>${fmt(x.price,5)}</td><td>${fmt(x.fee,3)}</td></tr>`).join('');
  const d=state.dec.slice(-60).reverse();
  $('dec').querySelector('tbody').innerHTML=d.map(x=>
    `<tr><td>${new Date(x.ts_ms).toISOString().slice(11,19)}</td><td class="reason">${x.signal_reason}</td><td>${x.allowed?'TAK':'NIE'}</td><td>${x.risk_reason}</td><td>${fmt(x.position,3)}</td></tr>`).join('');
}
$('kill').onclick=()=>fetch('/api/kill',{method:'POST'});
$('resume').onclick=()=>fetch('/api/resume',{method:'POST'});
window.addEventListener('resize',()=>{drawChart();drawEquity();});

const DATA=window.__DESK_DATA__;
function initReplay(){
  // Tryb statyczny (GitHub Pages): cała sesja zaszyta w HTML, JS odtwarza
  // ją bar po barze — „jak na żywo", bez serwera i bez WebSocketów.
  $('dot').className='dot on';
  $('sym').textContent=DATA.config.symbol+' · '+DATA.config.timeframe+' · REPLAY';
  $('strat').textContent='strategia: '+DATA.config.strategy;
  $('kill').style.display='none';$('resume').style.display='none';
  const hdr=document.querySelector('header');
  const btn=document.createElement('button');btn.id='play';btn.textContent='▶ play';
  const speed=document.createElement('select');speed.id='speed';speed.className='tag';
  [1,2,5,10].forEach(x=>{const o=document.createElement('option');o.value=x;o.textContent=x+'x';speed.appendChild(o);});
  const prog=document.createElement('input');prog.type='range';prog.id='prog';
  prog.min=0;prog.max=DATA.bars.length-1;prog.value=0;prog.style.width='170px';
  const lbl=document.createElement('span');lbl.className='tag mono';lbl.id='pos';
  lbl.textContent='0/'+DATA.bars.length;
  hdr.appendChild(btn);hdr.appendChild(speed);hdr.appendChild(prog);hdr.appendChild(lbl);
  let i=0,timer=null;
  function push(i){
    const barTs=DATA.bars[i].ts_ms;
    update({type:'snapshot',data:{
      config:DATA.config,
      bars:DATA.bars.slice(0,i+1),
      equity_curve:DATA.equity_curve.slice(0,i+1),
      decisions:DATA.decisions.slice(0,i+1),
      fills:DATA.fills.filter(f=>f.ts_ms<=barTs),
      risk:(DATA.decisions[i]&&DATA.decisions[i].risk)||DATA.risk,
      metrics:DATA.metrics,
      last_price:DATA.bars[i].close
    }});
  }
  function frame(){
    i++;
    if(i>=DATA.bars.length){pause();return;}
    prog.value=i;lbl.textContent=i+'/'+DATA.bars.length;push(i);
  }
  function play(){if(timer)return;timer=setInterval(frame,150/parseInt(speed.value,10));btn.textContent='⏸ pauza';}
  function pause(){clearInterval(timer);timer=null;btn.textContent='▶ play';}
  btn.onclick=()=>timer?pause():play();
  prog.oninput=()=>{i=parseInt(prog.value,10);lbl.textContent=i+'/'+DATA.bars.length;push(i);};
  speed.onchange=()=>{if(timer){pause();play();}};
  push(0);play();
}
if(DATA){initReplay();}else{connect();}
</script></body></html>"""


class DeskRuntime:
    """Desk + źródło świec + subskrybenci (WebSocket). """

    def __init__(self, desk: Desk, bars: "object", interval: float = 0.05):
        self.desk = desk
        self.bars = bars
        self.interval = interval
        self._queues: "set[queue.Queue]" = set()
        self._thread: "threading.Thread | None" = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def subscribe(self) -> "queue.Queue":
        q: "queue.Queue" = queue.Queue(maxsize=20)
        with self._lock:
            self._queues.add(q)
        # od razu daj obecny stan, żeby klient nie czekał na pierwszy bar
        try:
            q.put_nowait(json.dumps({"type": "snapshot", "data": self.desk.snapshot()}))
        except queue.Full:
            pass
        return q

    def unsubscribe(self, q: "queue.Queue") -> None:
        with self._lock:
            self._queues.discard(q)

    def _broadcast(self, msg: str) -> None:
        with self._lock:
            qs = list(self._queues)
        for q in qs:
            try:
                q.put_nowait(msg)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    pass

    def _loop(self) -> None:
        try:
            rows = self.bars.to_dicts() if hasattr(self.bars, "to_dicts") else list(self.bars)
            inds = compute_indicators(bars_to_frame(rows))
            for i, bar in enumerate(rows):
                if self._stop.is_set():
                    break
                row = {k: float(inds[k][i]) for k in inds}
                self.desk.on_bar(bar, ind_row=row)
                self._broadcast(json.dumps({"type": "snapshot", "data": self.desk.snapshot()}))
                time.sleep(self.interval)
        finally:
            self._broadcast(json.dumps({"type": "end"}))

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()


def create_app(runtime: DeskRuntime) -> FastAPI:
    app = FastAPI(title="quantlab desk", docs_url=None, redoc_url=None)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return HTML

    @app.get("/api/state")
    def api_state() -> dict:
        return {"type": "snapshot", "data": runtime.desk.snapshot()}

    @app.post("/api/kill")
    def api_kill(reason: str = "ręczny kill switch") -> dict:
        runtime.desk.kill(reason)
        return {"ok": True}

    @app.post("/api/resume")
    def api_resume() -> dict:
        runtime.desk.resume()
        return {"ok": True}

    @app.post("/api/risk")
    def api_risk(name: str, value: float) -> dict:
        return runtime.desk.set_risk(name, value)

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        q = runtime.subscribe()
        try:
            while True:
                try:
                    msg = await asyncio.wait_for(asyncio.to_thread(q.get), timeout=30.0)
                except asyncio.TimeoutError:
                    await websocket.send_json({"type": "ping"})
                    continue
                if msg is None:
                    break
                await websocket.send_text(msg)
        except Exception:
            pass
        finally:
            runtime.unsubscribe(q)

    return app


def run_demo(port: int = 8000, n_bars: int = 2000, interval: float = 0.05,
             strategy: str = "rsi", timeframe: str = "1m") -> None:
    """Syntetyczny desk na żywo + dashboard. Dla podglądu i testów UI."""
    from .desk import DeskConfig
    from .risk import RiskLimits

    bars = generate_bars(n=n_bars, timeframe_ms=60_000, seed=7)
    desk = Desk(
        DeskConfig(
            symbol="SYNTH",
            timeframe=timeframe,
            strategy=strategy,
            risk=RiskLimits(
                max_position_pct=0.3,
                max_daily_loss_pct=0.20,
                max_drawdown_pct=0.50,
            ),
        )
    )
    runtime = DeskRuntime(desk, bars.to_dicts(), interval=interval)
    runtime.start()
    app = create_app(runtime)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")


def run_dashboard(desk: Desk, bars: "object", port: int = 8000, interval: float = 0.05) -> None:
    runtime = DeskRuntime(desk, bars, interval=interval)
    runtime.start()
    uvicorn.run(create_app(runtime), host="0.0.0.0", port=port, log_level="warning")
