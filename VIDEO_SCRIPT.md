# Afterglow — 3 minute demo script

Format: screen recording of the live deployment (or the local demo with
`DEMO_MODE=1`). English captions on screen; voiceover optional. Total 2:55.

| Time | On-screen caption | Voiceover / action |
|---|---|---|
| 0:00–0:15 | **COPY A SNIPER 30 SECONDS LATE. THE EDGE IS GONE.** | Hook over the first screen. The Hero · Sniper wallet is already loaded — no blank chart. |
| 0:15–0:40 | **HERO — SNIPER · +14.2% AT 0s · −36.2% AT 30s · UNCOPYABLE** | Move the crosshair 0s → 5s → 30s. The curve collapses, then shows the 60s revival — call out that it is mark-driven (`outlier.share = 1.0`). The stamp reads UNCOPYABLE. |
| 0:40–1:00 | **SURVIVOR — SMART #2 · +8.0% AT 0s · +7.6% AT 30s · COPYABLE** | Click Survivor · Smart #2. The curve stays above zero; the stamp turns green. "Slow is copyable; fast is not." |
| 1:00–1:20 | **EXECUTION COST · 0% → 1% → 2%** | Click 1.0% then 2.0%. The curve, KPIs, ladder, breakeven and stamp recalculate instantly. "The simulator only subtracts cost; it does not re-run sizing." |
| 1:20–1:40 | **BREAKEVEN DELAY** | Point at the Breakeven KPI: `Edge dies at 14s`, `Survives >600s`, or `Negative at 0s`. |
| 1:40–2:10 | **MARKET SCAN · X OF Y TRENDING WALLETS TURN UNPROFITABLE AFTER 30s** | Open Market Scan. Read the aggregate stat, sort by 30s, click a row — its full curve opens instantly. |
| 2:10–2:30 | **SHARE CARD · 1200×630 PNG** | Press Share Card. Show the downloaded card: stamp, short address, decay curve, 0s vs 30s, breakeven, fidelity band, domain. |
| 2:30–2:45 | **HONESTY · FIDELITY BAND · COMMON SET · LIVE vs CACHED** | Open Details. Show trades, common set, fidelity, dropped trades. Point at the header badge: `Cached · <timestamp> UTC`. |
| 2:45–2:55 | **AFTERGLOW · DATA BY COINGECKO · READ-ONLY** | End on the ladder with Hero and Survivor side by side. "Copy delay, not luck." |

## Recording notes

- The live deployment is at https://afterglow.mk84.business/. Benchmark tabs are
  served from the warm cache, so the take does not wait on CoinGecko. The hero
  loads on first paint; there is no blank chart to cut around.
- Start on the Single Wallet view; the Hero wallet loads automatically.
- Keep the crosshair moving: 0s → 10s → 30s → 600s. The tooltip is part of the
  story.
- Click Survivor and then Hero at least once so the contrast is on camera. The
  Demo picks row also opens Sniper (ref) `2k2j…` and the Snowball `gtagy…`
  market example directly.
- Toggle 1.0% cost during the Market Scan segment if you want to show the
  aggregate moving.
- The share card is generated locally in Canvas; no network request.

## Caption-safe claims

- Hero sniper: 24 priced trades, 24 common; +14.21% at 0s, −16.87% at 5s,
  −36.25% at 30s, +17.33% at 60s; fidelity 0.87%, coverage 100%. The 60s
  revival is shown, not smoothed away, and is explicitly caveated:
  `outlier.share = 1.0` — one trade drives the jump, so the UI labels it
  "small sample, mark-driven".
- Reference sniper: 90 priced trades. +0.81% at 0s, about the size of the
  0.80% median fidelity error, so **within measurement error at 0s**; −1.98%
  at 30s.
- Smart #1: 42 analyzed / 29 common; −13.74% at 0s and −15.14% at 30s. A
  profitable trader whose copy loses from the start.
- Smart #2: 71 analyzed / 63 common; +8.00% at 0s, +7.60% at 30s and +7.23% at
  300s; never halves. COPYABLE at 30s.
- Bot: 290 analyzed / 205 common; −1.23% at 0s and −1.71% at 600s.
- "Return on copied notional" is gross, including unrealized mark-to-market:
  (realized + unrealized) PnL ÷ total USD the copier deployed on buys. Open
  lots are marked at the latest pool candle, not exited; the return is not
  time-weighted and not a return on your own capital.
- Fidelity is the median error between the simulated 0s fill (candle + fee +
  impact) and the wallet's actual fill.
- The cost simulator subtracts a flat round-trip percentage. It is not a new
  replay.
- Market Scan uses a reduced budget (50 trades, 5 pools, 50 candle chunks) and
  is cached; say "sample of trending top traders", not "all Solana wallets".
