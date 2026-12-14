#!/usr/bin/env python
"""Build demo samples from top realized-PnL traders of trending Solana tokens.

The "smart wallet" story of the hackathon is about wallets people copy. Those
wallets surface in the top_traders endpoint of tokens that are actively
traded, not in the busiest pools (which are dominated by market-making bots).
This script:

  1. takes the base tokens of the trending Solana pools,
  2. asks CoinGecko for their top traders by realized PnL,
  3. screens those wallets over 30 days (minimum trades, bot signals),
  4. picks two non-bot traders plus one obvious bot for contrast,
  5. runs the real analysis and writes samples/<wallet>.json.

Usage:
    python scripts/build_smart_samples.py
    python scripts/build_smart_samples.py --tokens 6 --traders 30 --min-trades 40
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import defaultdict, deque
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.analyzer import QUOTE_MINTS, AnalyzeOptions, analyze_wallet  # noqa: E402
from app.cg_client import (  # noqa: E402
    CGError,
    CGPlanError,
    CGRateLimited,
    CoinGeckoClient,
)
from app.config import ConfigError, load_settings  # noqa: E402
from app.trending import detect_bot, events_from_trades  # noqa: E402
from build_samples import (  # noqa: E402
    summary_metrics,
    update_index,
    write_json,
)

# wrapped SOL, USDC, USDT: unsupported by top_traders
SKIP_MINTS = QUOTE_MINTS
EXCHANGE_HINTS = (
    "binance",
    "coinbase",
    "okx",
    "bybit",
    "kraken",
    "kucoin",
    "gate",
    "mexc",
    "bitget",
    "htx",
    "robinhood",
    "exchange",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--min-trades", type=int, default=40)
    parser.add_argument("--tokens", type=int, default=6)
    parser.add_argument("--traders", type=int, default=30)
    parser.add_argument("--checks", type=int, default=80)
    parser.add_argument("--routing-blocks", type=int, default=15)
    parser.add_argument("--min-interval", type=float, default=0.13)
    parser.add_argument("--max-trades", type=int, default=300)
    parser.add_argument("--max-pools", type=int, default=20)
    parser.add_argument("--max-candle-chunks", type=int, default=220)
    parser.add_argument("--max-fetch-pages", type=int, default=3)
    parser.add_argument("--out", type=Path, default=ROOT / "samples")
    return parser


def trending_token_mints(client: CoinGeckoClient, count: int) -> list[str]:
    listing = client.trending_pools()
    mints: list[str] = []
    for item in listing.data:
        base = (((item.get("relationships") or {}).get("base_token") or {}).get("data")) or {}
        token_id = str(base.get("id") or "")
        if "_" not in token_id:
            continue
        mint = token_id.split("_", 1)[1]
        if not mint or mint in SKIP_MINTS or mint in mints:
            continue
        mints.append(mint)
        if len(mints) >= count:
            break
    return mints


def collect_candidates(
    client: CoinGeckoClient, mints: list[str], traders: int
) -> list[dict]:
    found: dict[str, dict] = {}
    for mint in mints:
        try:
            result = client.top_traders(mint, traders=traders)
        except CGError as exc:
            print(f"  top_traders {mint[:8]}...: {exc}", file=sys.stderr)
            continue
        for row in result.data:
            address = row.get("address")
            if not address:
                continue
            label = str(row.get("label") or row.get("name") or "")
            if any(hint in label.lower() for hint in EXCHANGE_HINTS):
                continue
            try:
                pnl = float(row.get("realized_pnl_usd") or 0.0)
            except (TypeError, ValueError):
                continue
            if pnl <= 0:
                continue
            existing = found.get(address)
            if existing is not None and existing["realized_pnl_usd"] >= pnl:
                continue
            found[address] = {
                "wallet": address,
                "realized_pnl_usd": pnl,
                "source_token": mint,
                "label": label,
            }
    return sorted(found.values(), key=lambda row: row["realized_pnl_usd"], reverse=True)


def window_pnl(events) -> tuple[float, float]:
    """USD-FIFO realized PnL from the wallet's own 30-day trades (no costs).

    This filters out wallets whose all-time PnL is impressive but whose recent
    trades lost money. It is an approximation: buys and sells are paired in USD
    rather than token units, enough for a screening decision.
    """
    lots: dict[str, deque] = defaultdict(deque)
    realized = 0.0
    bought = 0.0
    for event in sorted(events, key=lambda item: item.ts):
        if event.usd <= 0:
            continue
        if event.side == "buy":
            lots[event.token].append(event.usd)
            bought += event.usd
            continue
        remaining = event.usd
        cost = 0.0
        while remaining > 1e-9 and lots[event.token]:
            lot = lots[event.token][0]
            take = min(lot, remaining)
            cost += take
            remaining -= take
            if take >= lot - 1e-9:
                lots[event.token].popleft()
            else:
                lots[event.token][0] = lot - take
        realized += event.usd - cost
    return realized, bought


def screen_candidates(
    client: CoinGeckoClient,
    candidates: list[dict],
    options: AnalyzeOptions,
    *,
    min_trades: int,
    routing_blocks: int,
    wanted_smart: int = 2,
) -> tuple[list[dict], dict | None]:
    now = int(time.time())
    start = now - options.days * 86400
    smart: list[dict] = []
    bot: dict | None = None
    bot_fallback: dict | None = None

    for index, candidate in enumerate(candidates):
        if len(smart) >= wanted_smart and bot is not None:
            break
        wallet = candidate["wallet"]
        try:
            result = client.wallet_trades(
                wallet, start, now, per_page=300, max_pages=2
            )
        except CGError as exc:
            print(f"  [{index + 1}] {wallet[:8]}... wallet_trades: {exc}", file=sys.stderr)
            continue
        events = events_from_trades(result.data)
        signals = detect_bot(events)
        wpnl, bought = window_pnl(events)
        code_list = [reason["code"] for reason in signals["reasons"]]
        codes = set(code_list)
        strong_bot = bool(codes & {"high_frequency", "round_trip_under_10s"})
        routing_only = (
            codes == {"multi_pool_same_block"}
            and signals["multi_pool_blocks"] <= routing_blocks
        )
        smart_ok = not strong_bot and (not signals["is_bot_like"] or routing_only)
        kind = "bot" if signals["is_bot_like"] and not routing_only else "human-ish"
        print(
            f"  [{index + 1}/{len(candidates)}] {wallet[:8]}... "
            f"pnl=${candidate['realized_pnl_usd']:,.0f} "
            f"wpnl=${wpnl:,.0f} traded=${bought:,.0f} trades={len(events)} "
            f"tph={signals['trades_per_hour']} mp_blocks={signals['multi_pool_blocks']} "
            f"{kind} {code_list}",
            file=sys.stderr,
        )
        if len(events) < min_trades:
            continue
        pick = {
            **candidate,
            "signals": signals,
            "trades_in_window": len(events),
            "window_pnl_usd": wpnl,
            "window_bought_usd": bought,
        }
        if smart_ok and len(smart) < wanted_smart and wpnl > 0:
            smart.append(pick)
            print("    -> picked smart trader", file=sys.stderr)
        elif signals["is_bot_like"] and not routing_only:
            if bot is None and wpnl > 0:
                bot = pick
                print("    -> picked bot sample", file=sys.stderr)
            elif bot_fallback is None:
                bot_fallback = pick

    return smart, bot or bot_fallback


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.min_interval > 0:
        settings = replace(settings, min_interval=args.min_interval)

    options = AnalyzeOptions(
        delays=(0, 1, 2, 5, 10, 30, 60, 120, 300, 600),
        size_usd=1000.0,
        fee=0.003,
        days=args.days,
        max_trades=args.max_trades,
        max_pools=args.max_pools,
        max_candle_chunks=args.max_candle_chunks,
        max_fetch_pages=args.max_fetch_pages,
    )
    client = CoinGeckoClient(settings)
    stats_before = client.stats()

    try:
        mints = trending_token_mints(client, args.tokens)
    except (CGPlanError, CGRateLimited, CGError) as exc:
        print(f"trending tokens failed: {exc}", file=sys.stderr)
        return 1
    if not mints:
        print("No trending token mints found.", file=sys.stderr)
        return 1
    print(f"tokens: {len(mints)}", file=sys.stderr)

    try:
        candidates = collect_candidates(client, mints, args.traders)
    except CGPlanError as exc:
        print(f"plan error: {exc}", file=sys.stderr)
        return 1
    print(f"profitable candidates: {len(candidates)}", file=sys.stderr)
    if not candidates:
        return 1
    candidates = candidates[: args.checks]

    smart, bot = screen_candidates(
        client,
        candidates,
        options,
        min_trades=args.min_trades,
        routing_blocks=args.routing_blocks,
    )
    if len(smart) < 2 or bot is None:
        print(
            f"Not enough picks: smart={len(smart)}, bot={'yes' if bot else 'no'}. "
            "Try more --checks, more --tokens or a lower --min-trades.",
            file=sys.stderr,
        )
        return 1

    entries = [
        {
            **smart[0],
            "wallet": smart[0]["wallet"],
            "label": "Smart trader (non-bot) #1",
            "kind": "smart",
        },
        {
            **smart[1],
            "wallet": smart[1]["wallet"],
            "label": "Smart trader (non-bot) #2",
            "kind": "smart",
        },
        {
            **bot,
            "wallet": bot["wallet"],
            "label": "Bot - no copyable edge",
            "kind": "bot",
        },
    ]

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    built = 0
    for entry in entries:
        wallet = entry["wallet"]
        print(
            f"analyzing {entry['label']} {wallet} "
            f"(30d top-trader pnl ${entry['realized_pnl_usd']:,.0f}) ...",
            file=sys.stderr,
        )
        try:
            analysis = analyze_wallet(
                client,
                wallet,
                options,
                on_stage=lambda stage: print(f"    stage: {stage}", file=sys.stderr),
            )
        except (CGPlanError, CGRateLimited) as exc:
            print(f"stopped: {exc}", file=sys.stderr)
            return 1
        except ValueError as exc:
            print(f"skip {wallet}: {exc}", file=sys.stderr)
            continue

        payload = {
            "wallet": wallet,
            "label": entry["label"],
            "analyzed_at": analysis.analyzed_at,
            "source": "coingecko",
            "selection": {
                "kind": entry["kind"],
                "source_token": entry["source_token"],
                "top_trader_realized_pnl_usd": entry["realized_pnl_usd"],
                "window_pnl_usd_estimate": entry.get("window_pnl_usd"),
                "bot_signals": entry["signals"]["reasons"],
            },
            "analysis": analysis.to_dict(),
        }
        file_name = f"{wallet}.json"
        write_json(out_dir / file_name, payload)
        update_index(
            out_dir,
            {
                "wallet": wallet,
                "label": entry["label"],
                "analyzed_at": analysis.analyzed_at,
                "file": file_name,
                "trades_analyzed": analysis.trades_analyzed,
                "pools_analyzed": analysis.pools_analyzed,
                "kind": payload["selection"]["kind"],
                "half_life_s": analysis.half_life_s,
                "half_life_bound_s": (
                    analysis.common_delays[-1] if analysis.common_delays else None
                ),
                **summary_metrics(analysis),
            },
        )
        built += 1
        print(
            f"  wrote {file_name}: {analysis.trades_analyzed} trades, "
            f"{analysis.pools_analyzed} pools, "
            f"{analysis.api.get('api_requests', 0)} API requests",
            file=sys.stderr,
        )

    delta = client.stats_delta(stats_before)
    print(
        f"built {built} sample(s); API requests this run: "
        f"{delta.get('api_requests', 0)} (cache hits: {delta.get('cache_hits', 0)}, "
        f"rate limits: {delta.get('rate_limited', 0)})",
        file=sys.stderr,
    )
    return 0 if built else 1


if __name__ == "__main__":
    raise SystemExit(main())
