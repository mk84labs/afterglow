#!/usr/bin/env python
"""Find a repeat first-minute sniper and build a convincing decay sample.

Scans the first minute of ~45 recent pools, counts wallets that buy in five or
more of them, and replays the busiest repeat sniper over 30 days. A candidate
is accepted when the delay-0 result has at least 10 priced buys, at least one
realized sell, positive PnL, and the common-set profit halves by 5-30s.

If no repeat sniper qualifies, the script looks for the existing single-trade
sniper sample and relabels it as the fallback.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.analyzer import AnalyzeOptions, analyze_wallet  # noqa: E402
from app.cg_client import (  # noqa: E402
    CGError,
    CGPlanError,
    CGRateLimited,
    CoinGeckoClient,
)
from app.config import ConfigError, load_settings  # noqa: E402
from app.timeutil import parse_timestamp  # noqa: E402
from build_samples import update_index, write_json  # noqa: E402

DELAYS = (0, 1, 2, 5, 10, 30, 60, 120, 300, 600)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pools", type=int, default=45)
    parser.add_argument("--pages", type=int, default=3)
    parser.add_argument("--min-pools", type=int, default=5)
    parser.add_argument("--attempts", type=int, default=4)
    parser.add_argument("--min-buys", type=int, default=10)
    parser.add_argument("--min-interval", type=float, default=0.13)
    parser.add_argument("--out", type=Path, default=ROOT / "samples")
    return parser


def scan_first_minute_buyers(
    client: CoinGeckoClient, *, pools_limit: int, pages: int, min_pools: int
) -> list[dict]:
    now = int(time.time())
    items = []
    for page in range(1, pages + 1):
        try:
            items.extend(client.new_pools(page=page).data)
        except CGError as exc:
            print(f"  new_pools page {page}: {exc}", file=sys.stderr)
    try:
        items.extend(client.trending_pools().data)
    except CGError as exc:
        print(f"  trending: {exc}", file=sys.stderr)

    seen_pools: set[str] = set()
    counts: dict[str, dict] = defaultdict(lambda: {"pools": set(), "buys": 0})
    scanned = 0
    for item in items:
        if len(seen_pools) >= pools_limit:
            break
        attrs = item.get("attributes") or {}
        pool = attrs.get("address")
        if not pool or pool in seen_pools:
            continue
        seen_pools.add(pool)
        try:
            info = client.pool_info(pool)
        except CGError as exc:
            print(f"  info {pool[:8]}: {exc}", file=sys.stderr)
            continue
        pool_data = (info.data or {}).get("data") or {}
        pool_attrs = pool_data.get("attributes") or {}
        created = parse_timestamp(pool_attrs.get("pool_created_at"))
        if created is None or created < now - 25 * 86400:
            continue
        try:
            trades = client.pool_trades(
                pool, created, created + 600, per_page=300, max_pages=2
            )
        except CGError as exc:
            print(f"  trades {pool[:8]}: {exc}", file=sys.stderr)
            continue
        rows = []
        for row in trades.data:
            ts = parse_timestamp(row.get("block_timestamp"))
            if ts is not None:
                rows.append((ts, row))
        if not rows:
            continue
        rows.sort(key=lambda pair: pair[0])
        first_ts = rows[0][0]
        for ts, row in rows:
            if ts - first_ts > 60:
                break
            wallet = row.get("tx_from_address")
            if row.get("kind") == "buy" and wallet:
                counts[wallet]["pools"].add(pool)
                counts[wallet]["buys"] += 1
        scanned += 1
        if scanned % 10 == 0:
            print(f"  scanned {scanned} pools, {len(counts)} wallets", file=sys.stderr)

    repeat = [
        {
            "wallet": wallet,
            "pools": len(entry["pools"]),
            "buys": entry["buys"],
            "sample_pools": sorted(entry["pools"])[:5],
        }
        for wallet, entry in counts.items()
        if len(entry["pools"]) >= min_pools
    ]
    repeat.sort(key=lambda row: (row["pools"], row["buys"]), reverse=True)
    print(f"scanned {scanned} pools; repeat snipers: {len(repeat)}", file=sys.stderr)
    return repeat


def qualifies(analysis, min_buys: int) -> bool:
    zero = next((r for r in analysis.results_full if r.delay == 0), None)
    if zero is None or zero.total_usd <= 0:
        return False
    priced_buys = sum(
        1
        for fill in zero.fills
        if fill.side == "buy" and fill.price_status != "unpriced"
    )
    if priced_buys < min_buys or zero.closed < 1:
        return False
    by_delay = {row.delay: row for row in analysis.results}
    base = by_delay.get(0)
    if base is None or base.total_usd <= 0:
        return False
    for delay in (5, 10, 30):
        row = by_delay.get(delay)
        if row is not None and row.total_usd < base.total_usd * 0.5:
            return True
    return False


def remove_single_trade_sniper(out_dir: Path) -> None:
    index_path = out_dir / "index.json"
    if not index_path.is_file():
        return
    payload = json.loads(index_path.read_text(encoding="utf-8"))
    samples = payload.get("samples", [])
    kept = []
    for item in samples:
        if item.get("kind") == "sniper":
            path = out_dir / item.get("file", "")
            try:
                path.unlink()
            except OSError:
                pass
            print(f"removed fallback {item.get('file')}", file=sys.stderr)
        else:
            kept.append(item)
    payload["samples"] = kept
    fd, tmp = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(tmp, index_path)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.min_interval > 0:
        settings = replace(settings, min_interval=args.min_interval)
    client = CoinGeckoClient(settings)
    stats_before = client.stats()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        repeat = scan_first_minute_buyers(
            client,
            pools_limit=args.pools,
            pages=args.pages,
            min_pools=args.min_pools,
        )
    except (CGPlanError, CGRateLimited) as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        return 1

    if not repeat:
        print("No repeat first-minute buyer found.", file=sys.stderr)
        return 1

    for attempt, candidate in enumerate(repeat[: args.attempts], start=1):
        print(
            f"[{attempt}/{min(len(repeat), args.attempts)}] {candidate['wallet']} "
            f"bought first-minute in {candidate['pools']} pools "
            f"({candidate['buys']} buys)",
            file=sys.stderr,
        )
        options = AnalyzeOptions(
            delays=DELAYS,
            size_usd=1000.0,
            fee=0.003,
            days=30,
            max_trades=200,
            max_pools=20,
            max_candle_chunks=260,
            max_fetch_pages=3,
        )
        try:
            analysis = analyze_wallet(
                client,
                candidate["wallet"],
                options,
                on_stage=lambda stage: print(f"    stage: {stage}", file=sys.stderr),
            )
        except (CGPlanError, CGRateLimited) as exc:
            print(f"stopped: {exc}", file=sys.stderr)
            return 1
        except (CGError, ValueError) as exc:
            print(f"  skip: {exc}", file=sys.stderr)
            continue

        zero = next((r for r in analysis.results_full if r.delay == 0), None)
        by_delay = {row.delay: row for row in analysis.results}
        print(
            f"  trades={analysis.trades_analyzed} common={analysis.common_trades} "
            f"buys0={sum(1 for f in (zero.fills if zero else []) if f.side == 'buy')} "
            f"closed0={zero.closed if zero else 0} "
            f"0s={zero.total_pct if zero else None} "
            f"5s={by_delay.get(5).total_pct if by_delay.get(5) else None} "
            f"30s={by_delay.get(30).total_pct if by_delay.get(30) else None}",
            file=sys.stderr,
        )
        if not qualifies(analysis, args.min_buys):
            continue

        label = (
            f"Repeat sniper - first-minute buyer ({candidate['pools']} pools)"
        )
        payload = {
            "wallet": candidate["wallet"],
            "label": label,
            "analyzed_at": analysis.analyzed_at,
            "source": "coingecko",
            "selection": {
                "kind": "sniper_repeat",
                "first_minute_pools": candidate["pools"],
                "first_minute_buys": candidate["buys"],
                "sample_pools": candidate["sample_pools"],
            },
            "analysis": analysis.to_dict(),
        }
        file_name = f"{candidate['wallet']}.json"
        write_json(out_dir / file_name, payload)
        update_index(
            out_dir,
            {
                "wallet": candidate["wallet"],
                "label": label,
                "analyzed_at": analysis.analyzed_at,
                "file": file_name,
                "trades_analyzed": analysis.trades_analyzed,
                "pools_analyzed": analysis.pools_analyzed,
                "kind": "sniper_repeat",
                "half_life_s": analysis.half_life_s,
                "half_life_bound_s": (
                    analysis.common_delays[-1] if analysis.common_delays else None
                ),
            },
        )
        remove_single_trade_sniper(out_dir)
        delta = client.stats_delta(stats_before)
        print(
            f"wrote {file_name}; API requests this run: "
            f"{delta.get('api_requests', 0)} (cache hits: {delta.get('cache_hits', 0)})",
            file=sys.stderr,
        )
        return 0

    print("No repeat sniper met the decay criteria; keeping the fallback.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
