# Deploy

The app is a single FastAPI process. No database, no build step.

## This deployment

- **Domain:** https://afterglow.mk84.business/
- **Host:** AWS Ubuntu. Caddy terminates TLS and proxies to the app; the app
  itself binds `127.0.0.1` only.
- **Service:** `alphadecay.service` (one worker)
- **Env:** server-side only; never commit it

Update the code without touching `.env`, `data/` or `.venv/`:

```bash
# from the project folder on the operator machine
tar -czf - app web samples tests scripts README.md DEPLOY.md VIDEO_SCRIPT.md \
  .env.example pytest.ini requirements.txt requirements-dev.txt \
  | ssh <host> 'tar -xzf - -C /opt/alpha-decay-meter'
ssh <host> 'sudo systemctl restart alphadecay.service'
```

Then verify:

```bash
curl -fsS https://afterglow.mk84.business/api/health
curl -fsSo /dev/null -w '%{http_code}\n' https://afterglow.mk84.business/favicon.svg
```

## Environment

| Variable | Required | Meaning |
|---|---|---|
| `CG_API_KEY` | live mode | CoinGecko key, Analyst plan or above (wallet endpoints) |
| `CG_API_PLAN` | no | `pro` (default) or `demo` |
| `PORT` | no | HTTP port, default 8000 |
| `DEMO_MODE` | no | `1` = serve only precomputed samples, no API calls |
| `CG_MIN_INTERVAL` | no | Minimum seconds between CoinGecko calls (default 0.5) |
| `MAX_TRADES` | no | Per-analysis trade cap (default 300) |
| `MAX_CANDLE_CHUNKS` | no | Per-analysis 1000s candle-chunk cap (default 120) |
| `LIVE_ENABLED` | no | `1` opens live analysis. Default: on when `CG_API_KEY` is set, off otherwise. `0` keeps a keyed deployment demo-only. |
| `LIVE_MAX_CONCURRENT` | no | Simultaneous live analysis jobs (default 2). Extra requests get `503 live_busy`. |
| `LIVE_RATE_LIMIT_PER_MIN` | no | Analyses allowed per client IP per minute (default 6). Extra requests get `429 rate_limited`. |
| `LIVE_JOB_TIMEOUT_SECONDS` | no | Wall-clock limit per live job (default 300). The job is marked `error: timeout`. |
| `TRUST_PROXY` | no | `1` makes the rate limiter use the first `X-Forwarded-For` hop. Leave off unless a trusted proxy sets that header; otherwise clients can spoof it. |
| `BENCHMARK_TTL_SECONDS` | no | How long a refreshed benchmark stays fresh (default 21600 = 6h). |
| `BENCHMARK_PREWARM` | no | `1` refreshes stale benchmarks in a background thread on startup (default 1 when live). Bundled samples always load instantly. |
| `MARKET_SCAN_TTL_SECONDS` | no | Market Scan cache lifetime (default 21600 = 6h). |
| `MARKET_SCAN_WALLETS` | no | Wallets in one Market Scan (default 32, max 50). |
| `MARKET_SCAN_POOLS` | no | Trending pools scanned per pass (default 12, max 20). |
| `MARKET_SCAN_PER_POOL` | no | Traders taken from each pool per round (default 4, max 10). |
| `TOKEN_SCAN_TTL_SECONDS` | no | Token Scan cache lifetime (default 1800 = 30 min). |
| `TOKEN_SCAN_TRADERS` | no | Recent buyers replayed per token (default 10, max 10). |
| `TOKEN_SCAN_RATE_LIMIT` | no | New token scans per IP per 10 minutes (default 4). |
| `TOKEN_SCAN_MAX_CONCURRENT` | no | Simultaneous token scans (default 2). |
| `MARKET_SCAN_PREWARM` | no | `1` starts a Market Scan on startup when the cache is stale (default 1 when live). |

### Live quota guard

Live analysis is the only endpoint that spends CoinGecko quota. Even with a
key present, a public URL should not allow an unlimited number of jobs:

- At most `LIVE_MAX_CONCURRENT` analyses run at once. A new wallet beyond the
  cap is rejected immediately with `503 live_busy` (not queued).
- Each client IP may start `LIVE_RATE_LIMIT_PER_MIN` analyses per minute;
  beyond that the API returns `429 rate_limited`. The counter is in memory
  and resets on restart; run one worker only (see below).
- Every job has a wall-clock timeout. When it fires, the job is marked
  `error: timeout` and the client stops polling. The worker thread cannot be
  killed, so it may finish its in-flight request in the background; its result
  is discarded.
- Set `LIVE_ENABLED=0` to keep the deployment public in demo mode while a key
  is stored, or leave the key out entirely.

The per-wallet dedupe still applies: while a wallet's job is queued or running,
a second request returns the same job and does not take another slot.

Never commit `.env`. The key is read from the environment and is only sent in
the `x-cg-pro-api-key` header.

## Production command (live)

PowerShell:

```powershell
$env:CG_API_KEY = "<your-key>"
$env:LIVE_ENABLED = "1"
$env:LIVE_MAX_CONCURRENT = "2"
$env:PORT = "8000"
.venv\Scripts\uvicorn.exe app.server:app --host 0.0.0.0 --port $env:PORT --workers 1 --no-access-log
```

No `--reload`. Keep **one worker**: analysis jobs live in memory and the client
polls `GET /api/jobs/{id}`; a second worker would not see the first worker's
jobs. If you need horizontal scaling, move `JobStore` to Redis first.

## Production command (demo, no key)

```powershell
$env:DEMO_MODE = "1"
$env:PORT = "8000"
.venv\Scripts\uvicorn.exe app.server:app --host 0.0.0.0 --port $env:PORT --workers 1
```

Demo mode never calls CoinGecko. It serves `samples/index.json` and the JSON
files next to it. If a judge opens the live UI without a key or with a plan
error, the server also falls back to a sample when one exists, clearly marked
"Precomputed sample", and does the same when CoinGecko rate-limits the
analysis.

## Behind a proxy / CDN

`POST /api/analyze` returns immediately with a job id; the browser polls
`/api/jobs/{id}` every ~900 ms. This is deliberate: CloudFront and most proxies
cut requests around 60 seconds. Do not add buffering that holds the POST open;
jobs may take minutes on active wallets.

Recommended checks:

- `GET /api/health` returns `{"ok": true, ...}`.
- `GET /api/samples` returns the five demo samples.
- `POST /api/analyze` with a sample wallet in demo mode completes immediately.

## Warm caches and first paint

- `samples/` is loaded into memory at startup. A benchmark tab is a dictionary
  lookup, so the hero wallet paints in well under a second even on a cold
  process. The ladder and the dashboard use the same analysis object, so their
  numbers cannot drift.
- With a key, a daemon thread refreshes each benchmark into `data/benchmarks/`
  when it is older than `BENCHMARK_TTL_SECONDS`. The bundled sample is never
  overwritten and remains the fallback. The header badge says `Live` or
  `Cached · <timestamp>`.
- Market Scan is cached in `data/market_scan.json` for
  `MARKET_SCAN_TTL_SECONDS` and built one wallet at a time, round-robin across
  up to 12 trending pools (up to 32 wallets). Curated benchmark addresses are
  excluded so the same wallet cannot show a reduced-budget verdict. The first
  build takes minutes; later visits and restarts read the cache. `Rescan` is
  limited to 2 refreshes per IP per 10 minutes.
- Token Scan caches each query in `data/cache/token_scan/` for
  `TOKEN_SCAN_TTL_SECONDS` (30 min). Pool search uses the public
  GeckoTerminal API (`api.geckoterminal.com`), so the server needs outbound
  HTTPS there; trades and replays use the CoinGecko key. A fresh token scan
  runs in the background with progress polled by the UI.
- `BENCHMARK_PREWARM=0` / `MARKET_SCAN_PREWARM=0` turn the startup work off.
  Even when on, startup is not blocked: the HTTP server answers while the
  caches warm.

## Cache and files

- `data/cache/` holds CoinGecko JSON responses; it is gitignored. It must be
  writable. Persist it between restarts to save quota.
- `data/benchmarks/` holds refreshed benchmark analyses; gitignored.
- `data/market_scan.json` holds the Market Scan leaderboard; gitignored.
- `samples/` is committed and read-only at runtime.
- Static UI files live in `web/` and are served at `/`. `favicon.svg`,
  `apple-touch-icon.png`, `og-image.png` and `robots.txt` are generated by
  `scripts/gen_assets.py`.

## Security notes

- No wallet connection, no signing, no private keys.
- The API key is not logged, not written to the cache and never sent to the
  browser.
- The app is read-only and uses only public Solana addresses.
