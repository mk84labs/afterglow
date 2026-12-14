#!/usr/bin/env python
"""Build samples/*.json from live CoinGecko data.

Usage:
    python scripts/build_samples.py --entry "<wallet>|Display name" --entry "<wallet>|Other name"
    python scripts/build_samples.py --wallet <wallet>
    python scripts/build_samples.py --wallets-json wallets.json

wallets.json accepts [{"wallet": "...", "label": "..."}] or
{"wallets": [{"wallet": "...", "label": "..."}]}.

Samples are what DEMO_MODE=1 serves when no key (or no Analyst plan) is
available. They contain only public onchain data; no API key is written.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.analyzer import AnalyzeOptions, analyze_wallet, is_solana_address  # noqa: E402
from app.cg_client import (  # noqa: E402
    CGError,
    CGPlanError,
    CGRateLimited,
    CoinGeckoClient,
)
from app.config import ConfigError, load_settings  # noqa: E402
from app.trending import detect_bot, events_from_trades, trending_wallets  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wallet", action="append", default=[], help="wallet address")
    parser.add_argument(
        "--entry",
        action="append",
        default=[],
        metavar="ADDR|LABEL",
        help="wallet address plus a display label",
    )
    parser.add_argument("--wallets-json", type=Path, help="JSON file with wallets")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--delays", default="0,1,2,5,10,30,60,120,300,600")
    parser.add_argument("--size", type=float, default=1000.0)
    parser.add_argument("--fee", type=float, default=0.003)
    parser.add_argument("--max-trades", type=int, default=300)
    parser.add_argument("--max-pools", type=int, default=30)
    parser.add_argument("--max-candle-chunks", type=int, default=120)
    parser.add_argument("--max-fetch-pages", type=int, default=10)
    parser.add_argument("--out", type=Path, default=ROOT / "samples")
    parser.add_argument(
        "--discover",
        type=int,
        default=0,
        metavar="N",
        help="find N non-bot wallets from trending pools and build them",
    )
    parser.add_argument("--discover-pools", type=int, default=12)
    parser.add_argument("--discover-min-trades", type=int, default=30)
    parser.add_argument("--discover-checks", type=int, default=120)
    parser.add_argument(
        "--discover-only",
        action="store_true",
        help="print the discovered wallets instead of building samples",
    )
    return parser


def collect_entries(args: argparse.Namespace) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for wallet in args.wallet:
        entries.append({"wallet": wallet.strip(), "label": ""})
    for raw in args.entry:
        wallet, _, label = raw.partition("|")
        entries.append({"wallet": wallet.strip(), "label": label.strip()})
    if args.wallets_json:
        payload = json.loads(Path(args.wallets_json).read_text(encoding="utf-8"))
        items = payload.get("wallets", payload) if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            raise ValueError("wallets JSON must be a list or {\"wallets\": [...]}.")
        for item in items:
            if isinstance(item, dict) and item.get("wallet"):
                entries.append(
                    {"wallet": str(item["wallet"]).strip(), "label": str(item.get("label") or "")}
                )
    seen: set[str] = set()
    unique: list[dict[str, str]] = []
    for entry in entries:
        if entry["wallet"] in seen:
            continue
        seen.add(entry["wallet"])
        unique.append(entry)
    return unique


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def summary_metrics(analysis) -> dict:
    """Compact return/fidelity numbers for the demo index and first screen."""
    common = {row.delay: row for row in getattr(analysis, "results", [])}
    full = {row.delay: row for row in getattr(analysis, "results_full", [])}

    def pct(delay: int):
        row = common.get(delay) or full.get(delay)
        if row is None or row.total_pct is None:
            return None
        return row.total_pct

    fidelity = getattr(analysis, "fidelity", None) or {}
    return {
        "return_0s_pct": pct(0),
        "return_30s_pct": pct(30),
        "return_600s_pct": pct(600),
        "fidelity_pct": (
            fidelity.get("median_error_pct") if isinstance(fidelity, dict) else None
        ),
    }


def update_index(out_dir: Path, entry: dict) -> None:
    index_path = out_dir / "index.json"
    if index_path.is_file():
        payload = json.loads(index_path.read_text(encoding="utf-8"))
        samples = payload.get("samples", []) if isinstance(payload, dict) else []
    else:
        samples = []
    samples = [item for item in samples if item.get("wallet") != entry["wallet"]]
    samples.append(entry)
    samples.sort(key=lambda item: (item.get("label") or "", item["wallet"]))
    write_json(index_path, {"samples": samples})


def kind_from_label(label: str) -> str:
    text = (label or "").lower()
    if text.startswith("bot"):
        return "bot"
    if text.startswith("sniper"):
        return "sniper"
    return "smart"


def discover_wallets(
    client: CoinGeckoClient,
    options: AnalyzeOptions,
    *,
    count: int,
    pools: int,
    min_trades: int,
    max_checks: int = 120,
) -> list[dict]:
    """Pick wallets with enough recent trades that do not look like bots.

    High-volume wallets in trending pools are mostly bots, so candidates are
    ordered by fewest observed pool trades first: a manual trader with 30+
    trades over the week tends to appear only a handful of times in a 24h
    pool scan, while bots fill the top of the volume ranking.
    """

    now = int(time.time())
    start = now - options.days * 86400
    listing = trending_wallets(
        client,
        limit=max(300, count * 100),
        pools=pools,
        hours=24,
        now_ts=now,
    )
    candidates = [
        item for item in listing.get("wallets", []) if item.get("trades", 0) <= 200
    ]
    candidates.sort(
        key=lambda item: (
            int(item.get("trades", 0)),
            -float(item.get("volume_usd") or 0.0),
        )
    )
    print(
        f"trending candidates: {len(candidates)} (checking up to {max_checks})",
        file=sys.stderr,
    )

    chosen: list[dict] = []
    for candidate in candidates[:max_checks]:
        if len(chosen) >= count:
            break
        wallet = candidate["wallet"]
        try:
            result = client.wallet_trades(
                wallet, start, now, per_page=300, max_pages=2
            )
        except CGError as exc:
            print(f"  skip {wallet}: {exc}", file=sys.stderr)
            continue
        events = events_from_trades(result.data)
        signals = detect_bot(events)
        if signals["is_bot_like"]:
            codes = [reason["code"] for reason in signals["reasons"]]
            print(f"  skip bot-like {wallet}: {codes}", file=sys.stderr)
            continue
        if len(events) < min_trades:
            print(
                f"  skip {wallet}: {len(events)} trades in {options.days}d "
                f"(need {min_trades})",
                file=sys.stderr,
            )
            continue
        chosen.append(
            {
                "wallet": wallet,
                "trades_in_window": len(events),
                "signals": signals,
                "source_volume_usd": candidate.get("volume_usd"),
            }
        )
        print(
            f"  picked {wallet}: {len(events)} trades in {options.days}d, "
            f"{signals['trades_per_hour']}/hour",
            file=sys.stderr,
        )
    return chosen


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        entries = collect_entries(args)
    except (OSError, ValueError) as exc:
        print(f"Cannot read wallet list: {exc}", file=sys.stderr)
        return 2
    if not entries and not args.discover:
        print("No wallets given. Use --entry, --wallet or --wallets-json.", file=sys.stderr)
        return 2

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    options = AnalyzeOptions(
        delays=tuple(sorted({int(part) for part in args.delays.split(",") if part.strip()})),
        size_usd=args.size,
        fee=args.fee,
        days=args.days,
        max_trades=args.max_trades,
        max_pools=args.max_pools,
        max_candle_chunks=args.max_candle_chunks,
        max_fetch_pages=args.max_fetch_pages,
    )
    client = CoinGeckoClient(settings)
    stats_before = client.stats()

    if args.discover:
        try:
            discovered = discover_wallets(
                client,
                options,
                count=args.discover,
                pools=args.discover_pools,
                min_trades=args.discover_min_trades,
                max_checks=args.discover_checks,
            )
        except CGPlanError as exc:
            print(f"plan error: {exc}", file=sys.stderr)
            return 1
        except CGRateLimited as exc:
            print(f"rate limited: {exc}", file=sys.stderr)
            return 1
        if not discovered:
            print("No non-bot wallets with enough trades were found.", file=sys.stderr)
            return 1
        if args.discover_only:
            print(json.dumps(discovered, indent=2))
            return 0
        entries = [
            {"wallet": item["wallet"], "label": f"Trending #{index + 1}"}
            for index, item in enumerate(discovered)
        ]

    out_dir: Path = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    built = 0
    for entry in entries:
        wallet = entry["wallet"]
        label = entry["label"]
        if not is_solana_address(wallet):
            print(f"skip {wallet}: not a Solana address", file=sys.stderr)
            continue
        print(f"analyzing {wallet} ...", file=sys.stderr)
        try:
            analysis = analyze_wallet(client, wallet, options)
        except CGPlanError as exc:
            print(f"plan error: {exc}", file=sys.stderr)
            return 1
        except CGRateLimited as exc:
            print(f"rate limited: {exc}", file=sys.stderr)
            return 1
        except ValueError as exc:
            print(f"skip {wallet}: {exc}", file=sys.stderr)
            continue

        payload = {
            "wallet": wallet,
            "label": label,
            "analyzed_at": analysis.analyzed_at,
            "source": "coingecko",
            "analysis": analysis.to_dict(),
        }
        file_name = f"{wallet}.json"
        write_json(out_dir / file_name, payload)
        update_index(
            out_dir,
            {
                "wallet": wallet,
                "label": label,
                "analyzed_at": analysis.analyzed_at,
                "file": file_name,
                "trades_analyzed": analysis.trades_analyzed,
                "pools_analyzed": analysis.pools_analyzed,
                "kind": kind_from_label(label),
                "half_life_s": analysis.half_life_s,
                "half_life_bound_s": (
                    analysis.common_delays[-1] if analysis.common_delays else None
                ),
            },
        )
        built += 1
        print(
            f"  wrote {file_name}: {analysis.trades_analyzed} trades, "
            f"{analysis.pools_analyzed} pools, {analysis.api.get('api_requests', 0)} API requests",
            file=sys.stderr,
        )

    delta = client.stats_delta(stats_before)
    print(f"built {built} sample(s) in {out_dir}")
    print(
        f"API requests this run: {delta.get('api_requests', 0)} "
        f"(cache hits: {delta.get('cache_hits', 0)}, "
        f"rate limits: {delta.get('rate_limited', 0)})",
        file=sys.stderr,
    )
    return 0 if built else 1


if __name__ == "__main__":
    raise SystemExit(main())
