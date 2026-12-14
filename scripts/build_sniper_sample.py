#!/usr/bin/env python
"""Build one decaying sample from an early buyer of a fresh pool.

Trending pools are scanned for a sharp run-up in their first minute; the
earliest buyer of such a pool is then replayed over the token's trades with
the full delay grid. A candidate is accepted only when the 0s PnL is positive
and has collapsed by 5-30s.

Usage:
    python scripts/build_sniper_sample.py
    python scripts/build_sniper_sample.py --pools 12 --attempts 4
"""

from __future__ import annotations

import argparse
import math
import sys
import time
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
from build_samples import (  # noqa: E402
    summary_metrics,
    update_index,
    write_json,
)

DELAYS = (0, 1, 2, 5, 10, 30, 60, 120, 300, 600)
MIN_PRICED_AT_0S = 6
MIN_PRICED_AT_30S = 4


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pools", type=int, default=12)
    parser.add_argument("--attempts", type=int, default=4)
    parser.add_argument("--scan-seconds", type=int, default=600)
    parser.add_argument("--min-run-up", type=float, default=0.5)
    parser.add_argument("--min-interval", type=float, default=0.13)
    parser.add_argument("--out", type=Path, default=ROOT / "samples")
    return parser


def trade_price(trade: dict) -> float | None:
    side = trade.get("kind")
    value = (
        trade.get("price_to_in_usd")
        if side == "buy"
        else trade.get("price_from_in_usd")
    )
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if price > 0 else None


def pool_setup(client: CoinGeckoClient, limit: int):
    """Return early-buyer candidates ranked by their pool's first-minute run-up."""

    items = []
    for page in (1, 2):
        try:
            items.extend(client.new_pools(page=page).data)
        except CGError as exc:
            print(f"  new_pools page {page}: {exc}", file=sys.stderr)
    try:
        items.extend(client.trending_pools().data)
    except CGError as exc:
        print(f"  trending_pools: {exc}", file=sys.stderr)

    now = int(time.time())
    candidates = []
    seen_pools = set()
    for item in items:
        attributes = item.get("attributes") or {}
        pool = attributes.get("address")
        if not pool or pool in seen_pools:
            continue
        seen_pools.add(pool)
        try:
            info = client.pool_info(pool)
        except CGError as exc:
            print(f"  pool info {pool[:8]}: {exc}", file=sys.stderr)
            continue
        data = info.data if isinstance(info.data, dict) else {}
        pool_data = data.get("data") or {}
        attrs = pool_data.get("attributes") or {}
        created = parse_timestamp(attrs.get("pool_created_at"))
        base_ref = (
            (((pool_data.get("relationships") or {}).get("base_token") or {}).get("data"))
            or {}
        ).get("id") or ""
        if created is None or "_" not in base_ref:
            continue
        if created < now - 25 * 86400:
            continue
        mint = base_ref.split("_", 1)[1]
        try:
            trades = client.pool_trades(
                pool, created, created + 600, per_page=300, max_pages=2
            )
        except CGError as exc:
            print(f"  pool trades {pool[:8]}: {exc}", file=sys.stderr)
            continue
        rows = [row for row in trades.data if trade_price(row) is not None]
        if len(rows) < 3:
            continue
        rows.sort(key=lambda row: parse_timestamp(row.get("block_timestamp")) or 0)
        first_ts = parse_timestamp(rows[0].get("block_timestamp"))
        first_price = trade_price(rows[0])
        if first_ts is None or first_price is None:
            continue
        peak = first_price
        early_buyer = None
        for row in rows:
            ts = parse_timestamp(row.get("block_timestamp"))
            if ts is None:
                continue
            if ts - first_ts > 60:
                break
            price = trade_price(row)
            if price:
                peak = max(peak, price)
            if row.get("kind") == "buy" and row.get("tx_from_address"):
                early_buyer = early_buyer or row["tx_from_address"]
        run_up = peak / first_price - 1.0
        if early_buyer and run_up >= 0 and created > 0:
            candidates.append(
                {
                    "pool": pool,
                    "token": mint,
                    "name": str(attrs.get("name") or ""),
                    "created_at": created,
                    "run_up_60s": run_up,
                    "first_price_usd": first_price,
                    "buyer": early_buyer,
                }
            )
            if len(candidates) >= limit * 3:
                break

    candidates.sort(key=lambda row: row["run_up_60s"], reverse=True)
    return candidates


def zero_is_usable(analysis) -> tuple[bool, str]:
    """True when the replay actually priced the 0s point.

    A pool can have trades but no usable 0s candle (all fills unpriced); the
    summary line used to dereference ``None`` and crash the whole scan.
    """
    by_delay = {row.delay: row for row in analysis.results}
    zero = by_delay.get(0)
    if zero is None:
        return False, "no delay-0 result"
    if zero.trades_priced == 0:
        return False, f"no priced fill at 0s ({zero.unpriced} unpriced)"
    if zero.total_pct is None:
        return False, "0s return is unavailable"
    return True, ""


def fmt_pct(row) -> str:
    if row is None or row.total_pct is None:
        return "n/a"
    return f"{row.total_pct:.2f}%"


def sniper_counts_ok(priced0: int, priced30: int) -> bool:
    return priced0 >= MIN_PRICED_AT_0S and priced30 >= MIN_PRICED_AT_30S


def choose_sniper(picks: list[dict]) -> dict | None:
    """Most priced 0s fills wins; ties go to the larger 60s run-up.

    Deliberately ignores how dramatic the 0s percentage looks. ``order`` is a
    final deterministic tie-break when both counts and run-up are equal.
    """
    if not picks:
        return None
    return max(
        picks,
        key=lambda pick: (pick["priced0"], pick["run_up"], -pick["order"]),
    )


def decayed(analysis) -> tuple[bool, dict]:
    by_delay = {row.delay: row for row in analysis.results}
    zero = by_delay.get(0)
    if zero is None or zero.total_usd <= 0:
        return False, by_delay
    for delay in (5, 10, 30):
        row = by_delay.get(delay)
        if row is not None and row.total_usd < zero.total_usd * 0.5:
            return True, by_delay
    return False, by_delay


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

    try:
        candidates = pool_setup(client, args.pools)
    except (CGPlanError, CGRateLimited, CGError) as exc:
        print(f"setup failed: {exc}", file=sys.stderr)
        return 1
    candidates = [row for row in candidates if row["run_up_60s"] >= args.min_run_up]
    print(f"early-buyer candidates: {len(candidates)}", file=sys.stderr)
    if not candidates:
        print("No pool with an early run-up and an early buyer was found.", file=sys.stderr)
        return 1

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    tried = 0
    skipped_no_zero = 0
    skipped_too_few = 0
    skipped_no_decay = 0
    skipped_errors = 0
    passing: list[dict] = []

    for attempt, candidate in enumerate(candidates[: args.attempts], start=1):
        tried += 1
        age_days = max(1, min(30, math.ceil((now - candidate["created_at"]) / 86400) + 1))
        options = AnalyzeOptions(
            delays=DELAYS,
            size_usd=1000.0,
            fee=0.003,
            days=age_days,
            max_trades=120,
            max_pools=12,
            max_candle_chunks=260,
            max_fetch_pages=3,
            token_filter=candidate["token"],
        )
        print(
            f"[{attempt}/{min(len(candidates), args.attempts)}] pool {candidate['pool']} "
            f"run-up {candidate['run_up_60s']*100:.0f}% buyer {candidate['buyer']} "
            f"(token trades over {age_days}d)",
            file=sys.stderr,
        )
        try:
            analysis = analyze_wallet(
                client,
                candidate["buyer"],
                options,
                on_stage=lambda stage: print(f"    stage: {stage}", file=sys.stderr),
            )
        except (CGPlanError, CGRateLimited) as exc:
            print(f"stopped: {exc}", file=sys.stderr)
            return 1
        except (CGError, ValueError) as exc:
            skipped_errors += 1
            print(f"  skip: {exc}", file=sys.stderr)
            continue

        usable, reason = zero_is_usable(analysis)
        if not usable:
            skipped_no_zero += 1
            print(
                f"  skip: {reason} (trades={analysis.trades_analyzed})",
                file=sys.stderr,
            )
            continue

        ok, by_delay = decayed(analysis)
        zero = by_delay.get(0)
        print(
            f"  trades={analysis.trades_analyzed} priced0="
            f"{zero.trades_priced if zero else 0} "
            f"unpriced0={zero.unpriced if zero else 0}",
            file=sys.stderr,
        )
        print(
            f"  0s={fmt_pct(zero)}  5s={fmt_pct(by_delay.get(5))}  "
            f"30s={fmt_pct(by_delay.get(30))} decayed={ok}",
            file=sys.stderr,
        )
        full = {row.delay: row for row in analysis.results_full}
        priced0 = full[0].trades_priced if 0 in full else 0
        priced30 = full[30].trades_priced if 30 in full else 0
        print(
            f"  full priced: 0s={priced0} 30s={priced30} "
            f"(need {MIN_PRICED_AT_0S}/{MIN_PRICED_AT_30S})",
            file=sys.stderr,
        )
        if not sniper_counts_ok(priced0, priced30):
            skipped_too_few += 1
            print("  skip: too few priced fills for a usable sniper sample", file=sys.stderr)
            continue
        if not ok:
            skipped_no_decay += 1
            continue

        passing.append(
            {
                "order": attempt,
                "candidate": candidate,
                "analysis": analysis,
                "priced0": priced0,
                "priced30": priced30,
                "run_up": candidate["run_up_60s"],
            }
        )
        print(
            f"  qualified: priced0={priced0} priced30={priced30} "
            f"run-up={candidate['run_up_60s']*100:.0f}%",
            file=sys.stderr,
        )

    best = choose_sniper(passing)
    if best is None:
        print(
            f"None of {tried} candidate(s) qualified: {skipped_no_zero} had no "
            f"priced 0s result, {skipped_too_few} had fewer than "
            f"{MIN_PRICED_AT_0S}/{MIN_PRICED_AT_30S} priced fills, "
            f"{skipped_no_decay} did not decay, {skipped_errors} errored. "
            "Existing samples were not modified.",
            file=sys.stderr,
        )
        return 1

    candidate = best["candidate"]
    analysis = best["analysis"]
    label = "Sniper - early buyer, edge decays"
    payload = {
        "wallet": candidate["buyer"],
        "label": label,
        "analyzed_at": analysis.analyzed_at,
        "source": "coingecko",
        "selection": {
            "kind": "sniper",
            "source_pool": candidate["pool"],
            "source_token": candidate["token"],
            "pool_name": candidate["name"],
            "pool_created_at": candidate["created_at"],
            "run_up_60s": candidate["run_up_60s"],
            "first_price_usd": candidate["first_price_usd"],
            "priced_fills_0s": best["priced0"],
            "priced_fills_30s": best["priced30"],
            "selection_rule": "most priced 0s fills, tie -> largest 60s run-up",
        },
        "analysis": analysis.to_dict(),
    }
    file_name = f"{candidate['buyer']}.json"
    print(
        f"selected {candidate['buyer']} with {best['priced0']} priced 0s fills "
        f"and {best['priced30']} at 30s",
        file=sys.stderr,
    )
    write_json(out_dir / file_name, payload)
    update_index(
        out_dir,
        {
            "wallet": candidate["buyer"],
            "label": label,
            "analyzed_at": analysis.analyzed_at,
            "file": file_name,
            "trades_analyzed": analysis.trades_analyzed,
            "pools_analyzed": analysis.pools_analyzed,
            "kind": "sniper",
            "half_life_s": analysis.half_life_s,
            "half_life_bound_s": (
                analysis.common_delays[-1] if analysis.common_delays else None
            ),
            **summary_metrics(analysis),
        },
    )
    print(f"wrote {file_name}", file=sys.stderr)
    delta = client.stats_delta(stats_before)
    print(
        f"API requests this run: {delta.get('api_requests', 0)} "
        f"(cache hits: {delta.get('cache_hits', 0)})",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
