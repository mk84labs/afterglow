# Afterglow

**Copy a Solana wallet late and most of the edge is gone — Afterglow measures how much survives at every copy delay.**

**Live:** https://afterglow.mk84.business/

**Demo video:** https://x.com/MK84Labs/status/2132966179127926933

Afterglow replays a Solana wallet's real DEX trades at copy delays from 0s to
600s against CoinGecko Onchain 1-second pool candles. It subtracts the execution
costs a copier actually pays and answers one question:

> If you copy this wallet 30 seconds late, is the trade still worth taking?

Every wallet gets a deterministic verdict stamp — **COPYABLE**, **MARGINAL**,
**UNPROFITABLE** or **NO EDGE** (with **UNRATED** when too few trades can be
priced) — a **breakeven delay**, an **archetype**, and a shareable PNG card.

Data provided by [CoinGecko](https://www.coingecko.com).

## Screenshots

The landing moment: 20,000 desktop trades (4,000 on mobile/low-power) stream
from a bright 0s entry into a grey afterglow at 60s, over the live Market Scan
headline:

![Afterglow landing: particles cooling from a warm 0s entry to a grey afterglow at 60s beneath the headline and Market Scan stat](docs/landing.png)

The hero wallet — a sniper whose edge crosses zero within seconds:

![Afterglow hero: return by copy delay, verdict stamp and 30s survival ladder](docs/hero.png)

Market Scan — trending Solana wallets ranked by what survives a 30s copy:

![Market Scan: trending Solana wallets ranked by what survives a 30s copy delay](docs/market-scan.png)

Token Scan — recent buyers of a token, each replayed on 1-second candles:

![Token Scan: BONK buyers ranked by copy-delay decay](docs/token-scan.png)

## What it does

- **Per-wallet copy-delay decay** at 0s, 1s, 2s, 5s, 10s, 30s, 60s, 120s, 300s
  and 600s. Market Scan plots 0s, 10s, 30s, 60s and 600s; Token Scan plots 0s,
  5s, 10s, 30s, 60s, 300s and 600s.
- **Measured fidelity**: the median error between the simulated 0s fill (candle
  close + fee + impact) and the wallet's actual fill. A 30s result inside that
  error is stamped MARGINAL, not COPYABLE.
- **Common-set comparison**: the same priced trades are evaluated at every
  plotted delay; unpriced fills are excluded and coverage is shown, never
  counted as 0%.
- **Market Scan**: trending Solana wallets ranked by what survives a 30s copy,
  with an aggregate headline ("X of Y trending Solana wallets have no copyable
  edge after a 30s copy delay"), archetype pills, CSV export and rows that open
  their full curve.
- **Token Scan**: search a symbol or paste a mint to rank its recent active
  buyers by copy-delay decay. Pool lookup is GeckoTerminal; trades and replays
  use the CoinGecko client.
- **Execution-cost simulator**: 0% / 0.5% / 1.0% / 2.0% extra round-trip cost
  recalculates the curve, KPIs, ladder, stamp and breakeven client-side with no
  extra API calls.
- **Breakeven delay, paper-copy strip, compare overlay, guardrail JSON, CSV
  exports, permalinks and a 1200×630 PNG share card.**
- **Five bundled benchmark wallets, no API key**: a sharp hero decay, a
  reference sniper, two non-bot traders (one of each sign), and a bot.
- **Live lookup**: paste any Solana wallet with a CoinGecko Analyst+ key.
- **Read-only**: no wallet connection, no signing, no private keys.

Return is **gross, including unrealized mark-to-market**: (realized + unrealized)
PnL ÷ total USD the copier deployed on buys in the analyzed window. Open lots are
marked at the latest pool candle at analysis time, not exited; the cost to exit
is shown separately as `unrealized_net_usd` / `total_net_pct`. It is not
time-weighted and not a return on your own capital.

## All metrics are our own calculations

Every score Afterglow displays — returns at each delay, fidelity, breakeven
delay, half-life, verdict stamps, archetypes, guardrails, the execution-cost
simulation and the Market Scan aggregates — is Afterglow's own deterministic
calculation from raw market data. They are not CoinGecko ratings, and nothing
here is financial advice.

## Bundled samples (DEMO_MODE=1, no key)

A fresh clone reads these frozen JSON files and makes no external API call.

| Sample | Analyzed / common | 0s | 30s | Half-life | Stamp |
|---|---|---|---|---|---|
| Hero · Sniper (Dec 13) | 24 / 24 | +14.2% | −36.2% | 2.1s | UNPROFITABLE |
| Sniper reference | 90 / 90 | +0.8% (within 0.80% error) | −2.0% | 0.65s | UNPROFITABLE |
| Smart trader #1 | 42 / 29 | −13.7% | −15.1% | n/a | UNPROFITABLE |
| Smart trader #2 (Survivor) | 71 / 63 | +8.0% | +7.6% | >600s | COPYABLE |
| Bot | 290 / 205 | −1.2% | −1.2% | n/a | UNPROFITABLE |

The hero is a real early buyer of a fresh pool: +14.2% at 0s with 24 priced
fills, −36.2% at 30s, and it revives to +17.3% at 60s — **that 60s revival is
driven by one trade (`outlier.share = 1.0`)**, so the UI labels it "small
sample, mark-driven", and the curve is shown as computed, not smoothed. The
reference sniper's 0s edge is inside its own fidelity band, reported as *no
measurable edge*, not a win. **4 of 5** benchmark wallets are unprofitable
after a 30s copy delay.

### How samples are chosen

- **Smart and bot samples**: `top_traders` ranked by realized PnL on trending
  token mints; screen each wallet's own 30-day trades (minimum 40, bot signals);
  keep two non-bot wallets with positive window PnL plus one bot. A picked
  "smart" wallet can still be a negative copy (Smart #1 is).
- **Sniper sample**: fresh/trending pools with a first-minute run-up and their
  earliest buyer. A candidate needs a positive 0s return that halves by 30s,
  plus at least **6 priced fills at 0s and 4 at 30s**. Among qualifiers, pick the
  most priced 0s fills; ties go to the larger 60s run-up. The 0s percentage
  never drives selection.

## Setup

Requirements: Python 3.12 (what CI runs) and nothing else — no database, no
build step. Install dependencies:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

On Windows PowerShell use `.venv\Scripts\python.exe -m pip install -r requirements.txt`.

### Run in demo mode (no API key, no network calls)

```bash
DEMO_MODE=1 .venv/bin/python -m app.server
```

Windows PowerShell:

```powershell
$env:DEMO_MODE = "1"; .venv\Scripts\python.exe -m app.server
```

Open <http://127.0.0.1:8000>.

### Run live (CoinGecko Analyst+ key)

The wallet-trade and top-trader endpoints used for live numbers require an
Analyst plan or above (<https://www.coingecko.com/en/api/pricing>). Put
`CG_API_KEY` in the environment or in a `.env` file next to the app:

```bash
CG_API_KEY="<key>" DEMO_MODE=0 .venv/bin/python -m app.server
```

Windows PowerShell:

```powershell
$env:CG_API_KEY = "<key>"; $env:DEMO_MODE = "0"; .venv\Scripts\python.exe -m app.server
```

`CG_PRO_KEY` is accepted as an alias for `CG_API_KEY`. Never commit `.env`.

### `.env.example` (variable names only)

The repository ships `.env.example` with safe defaults and **no real keys**.
Copy it to `.env` (gitignored) or set variables inline. Variables it documents:

```
CG_API_KEY
CG_PRO_KEY
CG_API_PLAN
DEMO_MODE
HOST
PORT
CG_API_BASE
CG_CACHE_DIR
SAMPLES_DIR
CG_TIMEOUT
CG_MIN_INTERVAL
CG_MAX_RETRIES
CG_NETWORK
MAX_TRADES
MAX_POOLS
MAX_CANDLE_CHUNKS
MAX_FETCH_PAGES
LIVE_ENABLED
LIVE_MAX_CONCURRENT
LIVE_RATE_LIMIT_PER_MIN
LIVE_JOB_TIMEOUT_SECONDS
TRUST_PROXY
JOB_TTL_SECONDS
JOB_MAX_FINISHED
BENCHMARK_TTL_SECONDS
BENCHMARK_PREWARM
MARKET_SCAN_TTL_SECONDS
MARKET_SCAN_WALLETS
MARKET_SCAN_POOLS
MARKET_SCAN_PER_POOL
MARKET_SCAN_PREWARM
TOKEN_SCAN_TTL_SECONDS
TOKEN_SCAN_TRADERS
TOKEN_SCAN_RATE_LIMIT
TOKEN_SCAN_MAX_CONCURRENT
```

The following local paths and secrets are gitignored and must never be
committed: `.env`, `keys/`, `cache/`, `data/`.

## How CoinGecko API is used

CoinGecko Onchain is the market-data source for every live number in the app.
In live mode, **1-second on-chain pool candles** are the pricing backbone:
wallet fills, pool reserves and the 1-second candles around each fill come from
the CoinGecko API, and the replay is computed locally from those fills.

| Endpoint | Used for |
|---|---|
| `/onchain/networks/solana/wallets/{address}/trades` | Wallet fills, 30-day window |
| `/onchain/networks/solana/pools/{address}` | Reserves and side liquidity |
| `/onchain/networks/solana/pools/{address}/ohlcv/second` | **1-second on-chain pool candles** around fills |
| `/onchain/networks/solana/tokens/{address}/top_traders` | Candidate discovery for samples and Market Scan (beta) |
| `/onchain/networks/solana/trending_pools` | Trending tokens for Market Scan |
| `/onchain/networks/solana/new_pools` | Market Scan fallback / offline sniper search |
| `/onchain/networks/solana/pools/{address}/trades/range` | Early-buyer and pool-volume scan |
| GeckoTerminal `/search/pools?query=…&network=solana` | Token Scan: find the liquid pool for a symbol |
| GeckoTerminal `/networks/solana/tokens/{mint}/pools` | Token Scan: pools for a pasted mint |
| GeckoTerminal `/networks/solana/tokens/{mint}` | Token Scan: symbol, name and market metadata |

Candles are fetched in fixed 1000-second chunks aligned to epoch boundaries so
analyses on the same pool share cache files. The CoinGecko client sends the key
only in the `x-cg-pro-api-key` header, retries 5xx, honours `Retry-After`, and
caches JSON on disk (`data/cache/`, gitignored). GeckoTerminal pool/token lookups
are uncached except for a short in-memory autocomplete cache (60 s). If a live
job hits a missing key, plan error or rate limit it may fall back to a bundled
sample clearly marked as a sample. The verdict stamps and archetypes are
Afterglow's own deterministic rules, not CoinGecko ratings.

**Data provided by CoinGecko** (<https://www.coingecko.com>).

## How Solana is used

- **Wallets** are Solana addresses (32–44 base58 characters). The app is
  read-only: it never asks for a wallet connection, signature, seed phrase or
  private key.
- **Trades** are the wallet's onchain DEX fills on Solana (Raydium, Orca and
  other pools), pulled from CoinGecko Onchain and replayed at copy delays.
- **Tokens** are SPL mints. Token Scan searches a symbol or mint, picks its
  deepest pool, and ranks the pool's recent buyers.
- **Pricing** uses each pool's USDC/SOL reserve snapshot plus 1-second OHLCV
  candles around every fill; quote-base pools (wSOL/USDC/USDT) are skipped so a
  USD figure is never double-counted.

## Verdict rules

The same rules run in Python (`app/scoring.py`) and in the browser:

- **COPYABLE** — positive at 30s, outside the fidelity band, with coverage
  ≥ 60% and at least half of the 0s edge still present at 30s.
- **MARGINAL** — 30s edge inside the fidelity band, coverage below 60%, or at
  least half of the 0s edge already gone by 30s.
- **UNPROFITABLE** — not profitable at 0s, or not profitable at 30s. When the
  0s return is already at or below zero it is shown as **NO EDGE**.
- **UNRATED** — not enough priced trades to judge.

Breakeven is the first crossing below zero between the plotted delays,
interpolated linearly. With extra cost selected, the stamp and breakeven use the
cost-adjusted curve.

Archetypes are deterministic too: **Negative Edge** when 0s is not positive;
**Conviction Swing** when the edge survives at 30s and 600s with a slow
half-life; **MEV / Sniper** on a short half-life, a negative 30s, or a >60%
drop by 30s; **Momentum Scalper** otherwise.

## Caching and quota

- Benchmark samples load at startup; a benchmark tab is a dictionary lookup,
  never a CoinGecko call. With a key, a background thread refreshes each
  benchmark into `data/benchmarks/` after `BENCHMARK_TTL_SECONDS` (default 6h).
- Market Scan caches in `data/market_scan.json` (`MARKET_SCAN_TTL_SECONDS`,
  default 6h) and is built one wallet at a time, round-robin across up to 12
  trending pools (`MARKET_SCAN_POOLS=12`, 4 traders per pool, capped at
  `MARKET_SCAN_WALLETS`, default 32). Each wallet replay uses the Market Scan
  reduced per-wallet budget: `max_trades=50`, `max_pools=5` (up to 5 of that
  wallet's own pools, **not** the 12 discovery pools) and `max_candle_chunks=50`.
  A normal single-wallet analysis uses the larger defaults (`MAX_TRADES=300`,
  `MAX_POOLS=30`, `MAX_CANDLE_CHUNKS=120`). Curated benchmark addresses are
  excluded.
- On the live site the default Market Scan view is a **pinned Dec 14 snapshot**;
  Rescan runs a real live scan in a separate cache without overwriting it.
- Token Scan caches each resolved mint in `data/cache/token_scan/` for
  `TOKEN_SCAN_TTL_SECONDS` (60 min default in code; raised on the live server).
  A fresh query runs in the background and the UI polls progress. Up to
  `TOKEN_SCAN_TRADERS` (default 10) buyers are replayed.
- `POST /api/analyze` is limited per IP and by simultaneous live jobs; cached
  and benchmark reads stay unrestricted.

## Tests

```bash
pip install -r requirements-dev.txt
DEMO_MODE=1 python -m pytest -q
```

CI (`.github/workflows/test.yml`) runs the suite on Ubuntu and Windows (Python 3.12) with `DEMO_MODE=1`.

## Honest limitations

- **Afterglow scores a wallet's track record, not live signals. A trade gets
  scored once the market after it has been recorded, usually within minutes.**
  Each copied fill is priced from the 1-second candle at or after
  `trade time + delay` (lookahead 60s). If that candle has not been published
  yet, the fill is marked unpriced and excluded; a wallet with too few priced
  trades is shown as UNRATED rather than given a verdict.
- **Small samples.** Bundled benchmarks were chosen after the fact, not sampled
  randomly, and cover a few dozen to a few hundred trades each. Token Scan
  replays up to 10 recent buyers. The Hero Sniper's 60s revival is mark-driven
  (`outlier.share = 1.0`, one trade explains the jump) on a 24-trade sample and
  is labelled "small sample, mark-driven". Market Scan discovers candidates
  round-robin across up to 12 trending pools (`MARKET_SCAN_POOLS=12`, 4 traders
  per pool, capped at 32 wallets), and then replays each wallet with the reduced
  per-wallet budget (`max_trades=50`, `max_pools=5` of that wallet's own pools,
  `max_candle_chunks=50`); the "5 pools" is a per-wallet cap, not the number of
  discovery pools. It is a ranked sample of trending pools, not the whole
  market.
- **Fresh scans are slow.** A fresh (uncached) Token Scan replays up to 10
  buyers and takes about 55 seconds; BONK, WIF and JUP are pre-warmed on the
  live site so the featured chips open instantly. A full Market Scan build took
  about 11 minutes (685.6s) for the Dec 14 snapshot.
- **The live Market Scan serves a pinned Dec 14 snapshot by default.** It was
  captured 2026-12-14 at 19:11:01 UTC from 12 pools: 25 scanned, 19 rated, 6
  unrated; at 30s: 6 COPYABLE, 2 MARGINAL, 11 no copyable edge (1 UNPROFITABLE
  + 10 NO EDGE); median 30s return −0.06%. The live headline reads "11 of 19
  trending Solana wallets have no copyable edge after a 30s copy delay."
  Pinning keeps the default view and headline stable and instant; rescanning
  runs a fresh live scan separately.
- **0s and 1–2s copy delays are not achievable in practice.** Detection,
  signing and inclusion take time; priority fees/tips and failed transactions
  are not modelled.
- The **cost simulator** subtracts a flat round-trip percentage from each
  replayed return. It does not re-run position sizing or order-book impact.
- **Fidelity floor**: a value inside the median fidelity error is noise.
- Constant-product impact is an approximation; liquidity is the API's current
  snapshot, not historical.
- **Paper dollars are return-scaled** from the replay's percentage, not a
  compounding bankroll simulation. The strip warns when the chosen capital is
  above 1% of median pool depth.
- Archetypes and guardrail caps are transparent heuristics from the replayed
  curve and pool depth, not predictions or advice.
- Pools with no current sell depth are `unpriced`, not zero-impact; quote-base
  pools (wSOL/USDC/USDT) are skipped.
- Bot flags are heuristics, not proof; an active human can trip them.
- Live analyses run as in-memory jobs with concurrency, per-IP rate and timeout
  guards. Run one worker.

Data provided by [CoinGecko](https://www.coingecko.com). Read-only, no wallet
connection, not financial advice.

## Attribution

- Music: "Ossuary 6 - Air" by Kevin MacLeod (incompetech.com), licensed under
  Creative Commons: By Attribution 4.0 (https://creativecommons.org/licenses/by/4.0/).
