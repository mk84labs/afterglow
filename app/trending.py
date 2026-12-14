"""Suggest active wallets from trending Solana pools, with bot signals.

CoinGecko's trending pools endpoint returns pools, not wallets, so this scans
the recent trades of the busiest pools and ranks the transaction senders by
volume. Bots are flagged, never removed: the trading track wants to show them.

Signals (all observed on the scanned trades, never certain):
  * more than 20 trades per hour,
  * buy and sell of the same token less than 10 seconds apart,
  * trades in the same block across two or more pools, repeated in at least
    five blocks. A few such blocks are normal aggregator routing (one swap
    split across pools), so the count is reported but only a repeated pattern
    is treated as a signal.
"""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from .cg_client import CGError, CoinGeckoClient
from .timeutil import parse_timestamp

BOT_TRADES_PER_HOUR = 20.0
ROUND_TRIP_SECONDS = 10
MULTI_POOL_BLOCKS = 5


@dataclass(frozen=True)
class WalletEvent:
    wallet: str
    ts: int
    block: str
    pool: str
    token: str
    side: str
    usd: float


def event_from_trade(
    trade: dict[str, Any], wallet: str, index: int = 0
) -> WalletEvent | None:
    ts = parse_timestamp(trade.get("block_timestamp"))
    side = trade.get("kind")
    if ts is None or side not in {"buy", "sell"}:
        return None
    token = (
        trade.get("to_token_address") if side == "buy" else trade.get("from_token_address")
    )
    block = trade.get("block_number")
    return WalletEvent(
        wallet=wallet,
        ts=ts,
        block=str(block) if block is not None else f"no-block-{index}",
        pool=str(trade.get("pool_address") or ""),
        token=str(token or ""),
        side=str(side),
        usd=_float(trade.get("volume_in_usd")),
    )


def events_from_trades(trades: Iterable[dict[str, Any]]) -> list[WalletEvent]:
    events = []
    for index, trade in enumerate(trades):
        event = event_from_trade(
            trade, str(trade.get("tx_from_address") or ""), index
        )
        if event is not None:
            events.append(event)
    events.sort(key=lambda event: event.ts)
    return events


def detect_bot(events: Sequence[WalletEvent]) -> dict[str, Any]:
    ordered = sorted(events, key=lambda event: event.ts)
    if not ordered:
        return {
            "is_bot_like": False,
            "reasons": [],
            "trades_per_hour": 0.0,
            "round_trips_under_10s": 0,
            "max_pools_in_one_block": 0,
            "multi_pool_blocks": 0,
        }

    rate = _peak_trades_per_hour(ordered)
    reasons: list[dict[str, str]] = []
    if rate > BOT_TRADES_PER_HOUR:
        reasons.append(
            {
                "code": "high_frequency",
                "detail": f"{rate:.1f} trades/hour (over {BOT_TRADES_PER_HOUR:g})",
            }
        )

    last_by_token: dict[str, WalletEvent] = {}
    round_trips = 0
    for event in ordered:
        if not event.token:
            continue
        previous = last_by_token.get(event.token)
        if (
            previous is not None
            and previous.side != event.side
            and 0 < event.ts - previous.ts <= ROUND_TRIP_SECONDS
        ):
            round_trips += 1
        last_by_token[event.token] = event
    if round_trips:
        reasons.append(
            {
                "code": "round_trip_under_10s",
                "detail": f"{round_trips} opposite-side trade(s) on one token within "
                f"{ROUND_TRIP_SECONDS}s",
            }
        )

    pools_by_block: dict[str, set[str]] = defaultdict(set)
    for event in ordered:
        pools_by_block[event.block].add(event.pool)
    max_pools = max((len(pools) for pools in pools_by_block.values()), default=0)
    multi_pool_blocks = sum(1 for pools in pools_by_block.values() if len(pools) >= 2)
    if multi_pool_blocks >= MULTI_POOL_BLOCKS:
        reasons.append(
            {
                "code": "multi_pool_same_block",
                "detail": f"{multi_pool_blocks} blocks traded across multiple pools",
            }
        )

    return {
        "is_bot_like": bool(reasons),
        "reasons": reasons,
        "trades_per_hour": round(rate, 1),
        "round_trips_under_10s": round_trips,
        "max_pools_in_one_block": max_pools,
        "multi_pool_blocks": multi_pool_blocks,
    }


def _peak_trades_per_hour(ordered: Sequence[WalletEvent]) -> float:
    """Largest number of trades inside any rolling one-hour window."""
    left = 0
    peak = 0
    for right, event in enumerate(ordered):
        while event.ts - ordered[left].ts > 3600:
            left += 1
        peak = max(peak, right - left + 1)
    return float(peak)


def trending_wallets(
    client: CoinGeckoClient,
    *,
    limit: int = 5,
    pools: int = 3,
    hours: int = 24,
    max_pages_per_pool: int = 2,
    now_ts: int | None = None,
) -> dict[str, Any]:
    stats_before = client.stats()
    now = int(now_ts if now_ts is not None else time.time())
    start = now - hours * 3600

    listing = client.trending_pools()
    candidates = (listing.data or [])[:pools]

    totals: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"wallet": "", "volume_usd": 0.0, "trades": 0, "pools": set()}
    )
    events_by_wallet: dict[str, list[WalletEvent]] = defaultdict(list)
    scanned: list[dict[str, str]] = []
    errors: list[str] = []

    for item in candidates:
        attributes = item.get("attributes") or {}
        pool_address = attributes.get("address")
        if not pool_address:
            continue
        scanned.append(
            {"pool": pool_address, "name": str(attributes.get("name") or "")}
        )
        try:
            trades = client.pool_trades(
                pool_address,
                start,
                now,
                max_pages=max_pages_per_pool,
                min_volume_usd=50.0,
            )
        except CGError as exc:
            errors.append(f"{pool_address}: {exc}")
            continue
        for index, trade in enumerate(trades.data):
            wallet = trade.get("tx_from_address")
            if not wallet:
                continue
            row = totals[wallet]
            row["wallet"] = wallet
            row["volume_usd"] += _float(trade.get("volume_in_usd"))
            row["trades"] += 1
            row["pools"].add(pool_address)
            event = event_from_trade(trade, wallet, index)
            if event is not None:
                events_by_wallet[wallet].append(event)

    ranked = sorted(
        totals.values(),
        key=lambda row: (row["volume_usd"], row["trades"]),
        reverse=True,
    )[:limit]

    wallets = []
    for row in ranked:
        signals = detect_bot(events_by_wallet.get(row["wallet"], []))
        wallets.append(
            {
                "wallet": row["wallet"],
                "volume_usd": round(row["volume_usd"], 2),
                "trades": row["trades"],
                "pools": sorted(row["pools"]),
                "is_bot_like": signals["is_bot_like"],
                "reasons": signals["reasons"],
                "signals": {
                    "trades_per_hour": signals["trades_per_hour"],
                    "round_trips_under_10s": signals["round_trips_under_10s"],
                    "max_pools_in_one_block": signals["max_pools_in_one_block"],
                    "multi_pool_blocks": signals["multi_pool_blocks"],
                },
            }
        )

    return {
        "network": client.settings.network,
        "window_hours": hours,
        "pools_scanned": scanned,
        "wallets": wallets,
        "bot_signals_scope": "trades observed in the scanned pools only",
        "thresholds": {
            "trades_per_hour_gt": BOT_TRADES_PER_HOUR,
            "round_trip_seconds": ROUND_TRIP_SECONDS,
        },
        "ranking_basis": "volume_usd on the scanned trades; not skill or PnL",
        "bot_flags_window": f"{hours}h, scanned pools only (a partial window)",
        "api": client.stats_delta(stats_before),
        "warnings": errors,
    }


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
