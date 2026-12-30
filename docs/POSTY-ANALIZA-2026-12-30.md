# Analiza postów X (10 linków) + Grok Bot + 5-minutowe gry BTC

Data: 2026-12-30. Wszystkie posty przeczytane w całości (przez publiczne API
fxtwitter), artykuły 0xGull w 6 chunkach, plus weryfikacja repo na GitHubie
i dokumentacji Polymarket. Ocena wartości: ★★★ = wdrażamy / adaptujemy,
★★ = do dalszego badania, ★ = szum/marketing, ⚠ = scam/affiliate.

## 1. Post po poście

### @0xGull — „How to Connect Grok Bot to All Your Trading Platforms" ★★★
(3,97M wyświetleń, 3,9k bookmarków — najciekawszy materiał w zestawie)

Deklarowane wyniki (NIEZWERYFIKOWANE, traktować jak marketing): $100 →
$12 418 w 7 dni, 112 trades, 71% win rate. Ale **architektura jest konkretna
i sensowna** — to blueprint desku na pump.fun (Solana memecoiny):

- **Stack (3 darmowe repo, wszystkie zweryfikowane jako realne):**
  - `mnemox-ai/tradememory-protocol` (1,4k★, MIT) — warstwa pamięci jako
    **serwer MCP**: record_trade, reflect_on_trades, get_patterns,
    search_memory; decyzje SHA-256 hashowane (audit trail); 5 warstw pamięci;
    feature-complete od VIII 2026. Nie wykonuje zleceń.
  - `GMGNAI/gmgn-skills` (527★) — live dane pump.fun: holders, dev wallet,
    bundles, bonding curve (Solana/BSC/Base).
  - `HKUDS/Vibe-Trading` (33k★, lab HKU — autorzy LightRAG) — agent harness:
    skills, MCP tools, backtest engine, portfolio optimizer, dane US/HK/A-shares/
    crypto. Uwaga: fałszywe konto X i fałszywy token podszywający się pod projekt.
- **7 stanowisk desku:** SCOUT → FILTER → MEMORY → EXECUTOR → RISK → LOGGER →
  HEAD. „The seat that remembers never buys; the seat that buys never gets
  an opinion."
- **Filtr twardy (FILTER):** dev finansowany ze znanego rugga; ≥20% bundled
  w block 0; snipers ≥25%; top10 trzyma ≥40%; +140% w pierwszej godzinie —
  jeden fail = token martwy.
- **Brama pamięci (GATE):** match_score ≥80 → SKIP; 60–79 → WATCH (recheck
  10 min, drugi watch = SKIP); <60 → clear. **„Memory can only say no" —
  pamięć decyduje CZY, nigdy JAK DUŻO** (rozmiar zawsze 8% banku). To jest
  dokładnie nasza zasada z DECISIONS.md (LLM nie dotyka sizing).
- **RISK:** stop −6% ustawiany PRZED wejściem; trail po +12%; nigdy
  nie average down; zakaz re-entry w 30 min po stopie.
- **Pamięć = 611 strat z 47 publicznych botów** (po 2 tyg. logów), każdy
  rekord: pattern, token_facts, entry_reason, result, lesson; brakujące pole
  = „missing" (nie zgadywać). 24/39 własnych strat = TE SAME 4 błędy.
- **Niedzielny test uczciwości:** z 57 skipów 49 wyrzuciło −50%, 5 flat,
  3 poszły w górę (jedno 4×) — „pamięć, która nigdy nie gubi zwycięzcy,
  jest zbyt luźna". To jest nasz forward monitor!
- Bezpieczniki portfela: świeży wallet tylko na trading bank; seed NIGDY
  w czacie; tylko EXECUTOR ma klucz; wypłaty ręcznie; 24h paper przed live.
- **Do wdrożenia u nas:** (a) „pamięć tylko mówi NIE" — lista wzorców strat
  jako twardy filtr przed sygnałem; (b) niedzielny audyt skipów; (c) rekord
  straty w JSONL ma już 80% pól ich formatu.

### @PolRaviraj (chiński) — historia 13-latka z Shenzhen ★
Viralowa opowieść: agent Codeforces → fork na sports betting na kursach
azjatyckich bukmacherów (kursy 2–3 h przed zachodnimi), portfel $4,5M.
**Brak nazwy repo, brak weryfikacji — szablon viralowej bajki** (ten sam
wzorzec co gabagool22 poniżej). Wartość: pojęcie **odds-latency arbitrage**
(上海 przed Londynem) — potwierdza, że edge = dane szybciej niż kontrahent,
nie „lepsza prognoza". Nie do wdrożenia (brak kodu, legalność bukmacherska
w PL wątpliwa).

### @thegreatest_sv — agentic orchestration ★★
8 repo do orkiestracji agentów (realne): `ruvnet/claude-flow` (swarms),
`NousResearch/hermes-agent` (harness), `max-sixty/worktrunk` (parallel
execution), `a2aproject/A2A` (komunikacja agent-agent), `mem0ai/mem0`
(pamięć persistent), `BerriAI/litellm` (routing modeli), `e2b-dev/E2B`
(sandbox), `Arize-ai/phoenix` (observability). Wartość: kandydaci do Etapu
„many desks" — A2A/mem0/litellm mogą połączyć nasz desk + hflab + future
monitor w jeden układ. Nie pilne.

### @david_marco45 ⚠
„$68 → $750K, comment Claude, follow, DM" — **klasyczny engagement farm**,
zero repo, zero weryfikacji. Ignorować. (Jedyna wartość: koncept cross-
exchange arb na mispricingach — ale to wiemy od dawna, wymaga infrastruktury
colo, nie GitHuba.)

### @v1lrok — 11 repo do „apps AI" ★
Cytat Altmana prawdopodobnie zmyślony; repo realne, ale to tooling aplikacji
AI, nie trading. Marginalnie: `promptfoo` (red-team promptów), `Helicone`
(koszt wywołań LLM). Reszta (Haystack/Chainlit/Ragas) poza naszym zakresem.

### @evanmori — 6 botów, 1 reguła każdy ★★★
Najbardziej zgodny z naszym deskiem. Deklaracje (20 lat danych, niepodpisane):
Bollinger Bounce +148,6%, Donchian 55d +137,2%, EMA Cross +97,4%, Trailing
Stop +86,7%, MACD +59,8%, **Gap Fade −6,1%** (jedyny ujemny — zostawiony
w zestawie dla uczciwości). Job człowieka = 2 min/dzień: raport dzienny,
check stopów. **Size cap + stop per bot + JEDEN kill switch na wszystko.**
Repo: freqtrade, polakowo/vectorbt, ccxt. Plus cytat: „backtest, który
wygląda idealnie, zwykle nie jest. Paper first."
**Do wdrożenia u nas:** (a) strategia trailing-stop (mamy trail w MakerBroker
i RISK u 0xGull — zabrakło jako strategia); (b) gap fade jako strategia
kontrapunktowa; (c) format „reguła na bota + wspólny kill switch" mamy już
w RiskManager — potwierdzone z zewnątrz.

### @HappyNappyCakes + @Web3Yjy — legenda „gabagool22" ★
Ta sama opowieść w dwóch wersjach: portfel Polymarket `gabagool22`, +$868 862,
28 620 transakcji, **wszystkie 15-minutowe rynki BTC**, wejścia po 2–10¢,
„żadnej czerwonej straty", największa wygrana $4 696, „ferma maszyn". Linki
z ref-linkami (via=Jieee / via=WEB345) + telegramowy bot copy-trading →
**affiliate marketing**. „Zero czerwonych" przeczy matematyce takiego rynku
(i naszemu protokołowi: krzywa bez czerwonych = overfit/scam). Wartość:
potwierdza ARENĘ (krótkie okna BTC na Polymarket) i CENĘ WEJŚCIA 2–10¢
(jakkolwiek story jest zmyślone, mechanika rynku jest prawdziwa).

### @ZJPG123 — 5-minutowy desk Polymarket ★★★
Chiński, 22k views. Najbardziej konkretny mechanika-opis 5-minutowych gier
(patrz §3) + architektura: **Scout / Trader / Risk / Builder**.
- Strategia: czekać do ~2 min przed końcem; kupować stronę, która jest
  TANIEJ niż fair value (po opłatach ≥5¢ taniej), nigdy >70¢; skip 7/10
  okien; stawka $14, maks $170 przy najmocniejszym sygnale.
- Wyniki (NIEZWERYFIKOWANE, z ref-linkiem): +$10 774 / 23 dni, 20/21 dni
  zielonych, najgorszy dzień −$31, 6 692 transakcji.
- **Część uczciwa (najcenniejsza):** tydzień paper — KAŻDA wersja traciła,
  bo kupowanie „taniej strony" w KAŻDYM oknie zjadały opłaty. Dopiero
  selekcja okien (skip 7/10) odwróciła wynik. To dokładnie nasza analiza
  fee-drag!
- **Risk:** poranne review logów; 3 dni strat z rzędu → pause wszystkiego.
- **Builder napisał osobny terminal** na serwerze za $6/mc, bo „rutyny
  Grok Bota są za wolne na 2-minutowe okno" — LLM NIE jest w pętli
  sekundowej; kod jest, LLM tylko nadzoruje. Zgodne z DECISIONS.md.
- Paste-ready prompt dla Grok Bota — struktura 1:1 z naszym desk.

### @TheoShipsIt — „Claude Opus + 4 repo, $150 → $4 560" ★★
Repo realne: `TauricResearch/TradingAgents` (architektura desku), 
`tradermonty/claude-trading-skills` (TA/charty jako skills), 
`alsk1992/CloddsBot` (wykonanie Hyperliquid/Binance), 
`mnemox-ai/tradememory-protocol` (pamięć — znowu!). Wynik „36h +$4 410,
11 trades, 9 winners, **25× leverage**, before fees and slippage" —
przed opłatami = po słowach samAutor: ta liczba jest fikcją marketingową
(25× × 9 wygranych z rzędu to ruletka). Wartość: cztery twarde reguły
wejścia — BREAKOUT (15m zamknięcie poza range), VOLUME (≥2,5× średniej
30m), **BTC-filter** (BTC nie może iść przeciwko trade'owi), RISK (SL 1,5%,
TP 2,5%). Do testów w hflab jako kolejny grid parametrów (bez 25×!).

## 2. Co to jest Grok Bot (research)

Grok Bot = produkt xAI (ekosystem Grok/Grok Build): **agenci AI działający
na własnych komputerach w chmurze xAI** — potrafią:
- klonować i uruchamiać repo z GitHuba (własny sandbox/computer per bot),
- łączyć się w **group chaty (max 6 botów)** — „Trading Floor",
- tworzyć pod-botów (HEAD tworzy pamięć, komisje itd.),
- trzymać sekrety w secure secret store (klucze nie w czacie),
- mieć reguły Auto-review **poza czatem** („Ask first") — zatwierdzenie
  przez CZŁOWIEKA po ticket ID, nie przez tekst w rozmowie,
- Skills = udostępnione instrukcje/README jako „pluginy" (SKILL.md —
  analogia do MCP; tradememory jest serwerem MCP, więc wpięcie naturalne).

Kluczowy wzorzec bezpieczeństwa z ekosystemu (HyperGrok SETUP.md):
- **7 ról, tylko Execution Trader ma klucze**; API wallet „trade-only,
  cannot withdraw" — klucz bez zgody na wypłaty,
- **approval gate poza czatem** (bot, który potrafi czytać aprobatę, mógłby
  ją też napisać), zatwierdzanie po ID ticketu,
- trzy poziomy desku: research (bez klucza) → testnet (play money) →
  mainnet (małe stawki, każde wysłanie po ID),
- paper 2 tygodnie przed realnymi środkami; Trade Reviewer „never deletes
  a losing trade from the log — failed ideas are the data".

Realne deski na Grok Bota (znalezione, działające wzorce):
- `galleonlabs/hypergrok-trading-desk` (7 ról, 17 skills, Hyperliquid,
  MIT, v1.11) — Desk Lead / Market Analyst / Research Analyst / Strategist /
  Risk Manager / Execution Trader / Trade Reviewer (poza czatem, DM).
- `L1vsun/GrokBot-Trading-Desk__Setup-Prompt` (paste-ready 7-agentowy swarm:
  limity 3%/trade, 10% ekspozycji, −5% dzień → flat, veto Risk Managera).
- Wspiera też Claude Code / Cursor / Codex / Gemini CLI / Grok Build jako
  runtime — **nasz desk (FastMCP) to dokładnie ten sam wzorzec: agent pyta,
  kod egzekwuje, risk ma veto, logger nie kasuje strat.**

**Wnioski dla quantlab:** nasz desk == architektura z tych postów minus
chat: SCOUT≈live.py/CCXT, FILTER≈RiskManager.limits, MEMORY≈experiments.jsonl
+ (brakuje!) pattern-ów strat, EXECUTOR≈PaperBroker/MakerBroker, RISK≈
RiskManager (veto ✓), LOGGER≈JsonlStore (append-only ✓), HEAD≈MCP server.
Braki do nadrobienia: (1) memory gate na wzorcach strat, (2) niedzielny
audyt skipów, (3) ticket-ID approval w MCP przed live-exec.

## 3. 5-minutowe gry BTC (research — mechanika pełna)

**Produkt:** Polymarket „Bitcoin Up or Down" — binarny rynek na każde
5-minutowe okno, **288 sztuk dziennie**, otwierane na granicach epoki
Unix podzielnych przez 300 (24/7, tak samo BTC/ETH/SOL/XRP; Polymarket US
— regulowany CFTC — dodał je 27.10.2026).

- **Kontrakt:** 2 tokeny ERC-1155 (CTF): UP płaci $1.00 jeśli cena na
  zamknięcie okna ≥ cena otwarcia, inaczej DOWN; przegrany $0.00; remis
  → UP; gdy oracle nie da raportu → draw, oba tokeny $0.50.
- **Niezmiennik:** 1 UP + 1 DOWN = $1.00 — egzekwowany kontraktem;
  to podstawa arbitrażu obustronnego (kup obie strony < $1 − opłaty = zysk
  bez ryzyka, ale okno takie sytuacje ma rzadko i krótko).
- **Rozliczenie (KLUCZOWE, zmiana 7.08.2026):** NIE spot z Binance, tylko
  **Chainlink Data Streams TWAP** BTC/USD (od 14.08 lookback **60 s**) —
  strike = TWAP z ostatnich 60 s NA OTWARCIU okna, settlement = ta sama
  ścieżka na zamknięciu. Konsekwencje:
  - musisz SAM snapshotować cenę referencyjną na otwarciu (stream nie ma
    replay po disconnect),
  - TWAP „spłaszcza" końcówkę: ruch w ostatnich 5 s przenosi się ~1/6
    do wyniku — koniec okna jest mniej „binary" niż się wydaje,
  - rynek godzinny (btc-up-or-down-hourly) to INNY produkt: rozlicza
    świecę Binance BTC/USDT — nie mieszać kodu obu rynków.
- **Kanały danych:** Gamma API (discovery po deterministycznym slugu
  `btc-updown-5m-<unix>`; NIE sortować po start date — okna tworzone 24h
  wcześniej!), WebSocket PolyBolt `price.crypto.twap` (od 15.09.2026,
  autoryzacja CLOB), bezpośrednio Chainlink Data Streams (podpisane raporty,
  zegar ±5 s) gdy potrzebny oryginał.
- **CLOB:** hybrydowy (matching off-chain, rozliczenie on-chain Polygon,
  CTFExchange), mirrored books (bid UP @0.60 = ask DOWN @0.40), taker fee
  na zleceniach market, FoK dla bota, tick 0.001–0.1 zależnie od rynku.
- **Referencyjne repo (realne, do nauki):**
  - `Josh-Alot/polymarket_5min_bot` — edukacyjny: dwie strategie
    (arbitraż obustronny gdy ask(UP)+ask(DOWN) ≤ 1−edge; momentum tylko
    w końcówce i tylko gdy widzieliśmy otwarcie), paper mode z bankroll
    symulowanym, samobójstwo bankrolla = stop.
  - `Whitefield64/polymarket-trading-bot` — docs/market_mechanics.md
    (mechanika jak wyżej).
  - `docs.bravadotrade.com/guides/btc-5m-15m-bot` — runbook: rest limit
    orders i brać spread; brać tylko gdy fair value uciekło dalej niż fee;
    such run kilkuset okien zanim kapitał.
- **Matematyka strategy z @ZJPG123:** kupno „taniej strony" bez selekcji
  okien = fee-drag zjada wszystko (nasz wynik z backtestów 1:1); selekcja
  (skip 7/10, taniość ≥5¢ PO opłatach, cap 70¢) przenosi edge na
  okna z realnym ruchem. Uwaga PL: Polymarket dla Polaków jest
  nieosiągalny/ograniczony — **dla nas to model badawczy, nieArena
  wykonawcza** (patrz DECISIONS.md i ograniczenie użytkownika).

## 4. Co bierzemy do quantlab (kolejność)

1. **Memory gate (z 0xGull/tradememory):** JSONL strat → patterny → twardy
   blok „skip" przed sygnałem; pamięć mówi tylko NIE. (desk/memory_gate.py)
2. **Niedzielny audyt skipów** → workflow Actions liczący skuteczność bloków
   pamięci (dumped/flat/up) — analogia Sunday check + forward_monitor.
3. **Trailing-stop strategy + gap fade** (evanmori) do signals.py → matrix
   hflab rośnie do 8 strategii.
4. **Ticket-ID approval w MCP** (HyperGrok wzorzec): desk_approve(ticket_id)
   przed jakimkolwiek live-exec (Etap 5) — już w mcp_server.py jako szkielet.
5. **BTC-filter i volume-filter** (TheoShipsIt) jako warunki brzegowe w
   composite_vote (bez 25× leverage!).
6. **Polymarket 5-min symulator** (badawczy, paper): mechanika TWAP+60s,
   fee taker, invariant $1 — do testowania selekcji okien @ZJPG123 na
   naszych danych; bez realnych zakładów (PL + ryzyko).
7. **Tradememory-protocol** jako opcjonalny MCP-plugin do desku (środowisko
   już ma fastmcp — pi install + wpięcie narzędzi pamięci).

Nie bierzemy: leverage 25× (TheoShipsIt), pump.fun exec (wymaga Solana
portfela + memecoin ryzyko poza zakresem), sports/odds arb (legalność PL),
copy-bot Telegramy (affiliate scam), „gabagool22" jako wzorzec (unreal).
