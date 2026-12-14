"""Wallet analysis: fetch, budget, replay.

This is the layer the HTTP API calls. It spends CoinGecko calls deliberately:

  * trade pages are capped (MAX_FETCH_PAGES),
  * only the newest MAX_TRADES trades are analyzed,
  * a wallet that touched hundreds of pools is cut to its busiest MAX_POOLS,
  * candle windows [trade, trade+lookahead] are merged per pool and each
    1000-second chunk is fetched exactly once,
  * a chunk budget (MAX_CANDLE_CHUNKS) trims the oldest trades if needed,
  * every API request is counted and returned in the result.

Whatever gets dropped is reported, never silent.
"""

from __future__ import annotations

import math
import re
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from .cg_client import SECOND_CHUNK, CGError, CoinGeckoClient
from .config import Settings
from .engine import (
    DelayResult,
    MARK_STALE_S,
    PoolLiquidity,
    PriceSeries,
    ReplayConfig,
    Trade,
    alpha_half_life,
    alpha_half_life_bracket,
    alpha_half_life_robust,
    replay_all,
    size_cap_for,
)
from .timeutil import parse_timestamp
from .trending import detect_bot, events_from_trades

SOLANA_ADDRESS = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

# The common-set curve stops at the first delay where fewer than this share of
# trades have a price. Beyond it, full-set numbers and coverage are reported.
MIN_COMMON_COVERAGE = 80.0

# Hard ceiling for a single copy size. The API is public in live mode, so the
# client cannot ask for an arbitrarily large notional.
MAX_COPY_SIZE_USD = 1_000_000.0

# Base tokens that are really quote assets. Candles are fetched for the pool's
# base token, so when the base is wSOL/USDC/USDT the replay follows that leg
# while the wallet's edge sits in the other token. Both mints below were seen as
# a sample's base token; the list is shared with scripts/build_smart_samples.py.
QUOTE_MINTS = frozenset(
    {
        "So11111111111111111111111111111111111111112",  # wrapped SOL
        "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
        "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
    }
)


def is_solana_address(value: str) -> bool:
    return bool(SOLANA_ADDRESS.match((value or "").strip()))


@dataclass(frozen=True)
class AnalyzeOptions:
    delays: tuple[int, ...] = (0, 1, 2, 5, 10, 30, 60, 120, 300, 600)
    size_usd: float = 1000.0
    fee: float = 0.003
    days: int = 30
    max_trades: int = 300
    max_pools: int = 30
    max_candle_chunks: int = 120
    max_fetch_pages: int = 10
    lookahead_s: int = 60
    max_size_fraction: float = 0.01
    max_impact: float = 0.005
    token_filter: str | None = None
    deadline_monotonic: float | None = None

    def __post_init__(self) -> None:
        if not self.delays:
            raise ValueError("At least one delay is required.")
        if any(not isinstance(delay, int) or delay < 0 for delay in self.delays):
            raise ValueError("Delays must be non-negative integers.")
        if max(self.delays) > 3600:
            raise ValueError("Delays must be at most 3600 seconds.")
        if not 0.0 <= self.max_size_fraction <= 1.0:
            raise ValueError("max_size_fraction must be in [0, 1].")
        if not 0.0 <= self.max_impact <= 1.0:
            raise ValueError("max_impact must be in [0, 1].")
        if not math.isfinite(self.size_usd):
            raise ValueError("size must be a finite number.")
        if self.size_usd <= 0:
            raise ValueError("size must be positive.")
        if self.size_usd > MAX_COPY_SIZE_USD:
            raise ValueError(f"size must be at most {MAX_COPY_SIZE_USD:,.0f} USD.")
        if not math.isfinite(self.fee):
            raise ValueError("fee must be a finite number.")
        if not 0.0 <= self.fee < 1.0:
            raise ValueError("fee must be in [0, 1).")
        if not 1 <= self.days <= 30:
            raise ValueError("days must be between 1 and 30.")
        if self.max_trades < 1 or self.max_pools < 1 or self.max_candle_chunks < 1:
            raise ValueError("Budget limits must be positive.")
        if self.lookahead_s < 0:
            raise ValueError("lookahead_s must be >= 0.")

    @classmethod
    def from_settings(cls, settings: Settings) -> "AnalyzeOptions":
        return cls(
            max_trades=settings.max_trades,
            max_pools=settings.max_pools,
            max_candle_chunks=settings.max_candle_chunks,
            max_fetch_pages=settings.max_fetch_pages,
        )


@dataclass
class PoolMeta:
    address: str
    base_mint: str
    base_symbol: str
    liquidity: PoolLiquidity
    name: str


@dataclass
class Analysis:
    wallet: str
    network: str
    analyzed_at: str
    window_start: int
    window_end: int
    options: AnalyzeOptions
    trades_fetched: int
    window_complete: bool
    trades_analyzed: int
    first_trade_ts: int | None
    last_trade_ts: int | None
    dropped_trade_cap: int
    dropped_pool_cap: int
    dropped_chunk_cap: int
    dropped_unpriced: int
    dropped_quote_base: int
    pools_analyzed: int
    results: list[DelayResult]
    results_full: list[DelayResult]
    common_delays: tuple[int, ...]
    common_trades: int
    half_life_s: float | None
    half_life_robust_s: float | None
    half_life_bracket_s: dict[str, float] | None
    half_life_basis: str
    half_life_robust_base_usd: float | None
    api: dict[str, int]
    warnings: list[str]
    marking: dict[str, Any]
    bot: dict[str, Any]
    outlier: dict[str, Any] | None
    results_ex_top: list[DelayResult]

    @property
    def fidelity(self) -> dict[str, Any]:
        zero = next((result for result in self.results if result.delay == 0), None)
        definition = (
            "median |simulated delay-0 fill (candle close + fee + impact) "
            "- actual fill| / actual fill"
        )
        if zero is None:
            return {"median_error_pct": None, "samples": 0, "definition": definition}
        return {
            "median_error_pct": zero.fidelity_median_error_pct,
            "samples": zero.fidelity_samples,
            "definition": definition,
        }

    def to_dict(self) -> dict[str, Any]:
        fidelity = self.fidelity
        return {
            "wallet": self.wallet,
            "network": self.network,
            "source": "coingecko",
            "analyzed_at": self.analyzed_at,
            "window": {
                "from": self.window_start,
                "to": self.window_end,
                "days": self.options.days,
            },
            "params": {
                "delays": list(self.options.delays),
                "size_usd": self.options.size_usd,
                "fee": self.options.fee,
                "max_trades": self.options.max_trades,
                "max_pools": self.options.max_pools,
                "max_candle_chunks": self.options.max_candle_chunks,
                "lookahead_s": self.options.lookahead_s,
                "max_size_fraction": self.options.max_size_fraction,
                "max_impact": self.options.max_impact,
                "token_filter": self.options.token_filter,
            },
            "trades": {
                "fetched": self.trades_fetched,
                "window_complete": self.window_complete,
                "analyzed": self.trades_analyzed,
                "first_ts": self.first_trade_ts,
                "last_ts": self.last_trade_ts,
                "dropped_trade_cap": self.dropped_trade_cap,
                "dropped_pool_cap": self.dropped_pool_cap,
                "dropped_chunk_cap": self.dropped_chunk_cap,
                "dropped_unpriced": self.dropped_unpriced,
                "dropped_quote_base": self.dropped_quote_base,
            },
            "pools_analyzed": self.pools_analyzed,
            "results": [result_to_dict(result) for result in self.results],
            "results_full": [
                result_to_dict(result, include_fills=False)
                for result in self.results_full
            ],
            "common": {
                "delays": list(self.common_delays),
                "trades": self.common_trades,
                "total_trades": self.trades_analyzed,
                "min_coverage_pct": MIN_COMMON_COVERAGE,
            },
            "half_life_s": self.half_life_s,
            "half_life_robust_s": self.half_life_robust_s,
            "half_life_bracket_s": self.half_life_bracket_s,
            "half_life_basis": self.half_life_basis,
            "half_life_robust_base_usd": self.half_life_robust_base_usd,
            "fidelity": fidelity,
            "verdict": verdict_for(self.results, fidelity["median_error_pct"]),
            "marking": self.marking,
            "bot": self.bot,
            "outlier": self.outlier,
            "results_ex_top": [
                result_to_dict(result, include_fills=False)
                for result in self.results_ex_top
            ],
            "api": self.api,
            "warnings": self.warnings,
        }


def verdict_for(results: Any, fidelity_pct: float | None = None) -> dict[str, str]:
    """One plain-language line for the top of a wallet result."""

    def field(row: Any, name: str):
        if isinstance(row, Mapping):
            return row.get(name)
        return getattr(row, name, None)

    by_delay = {}
    for row in results or []:
        delay = field(row, "delay")
        if delay is not None:
            by_delay[int(delay)] = row
    zero = by_delay.get(0)
    thirty = by_delay.get(30)
    p0 = field(zero, "total_pct") if zero is not None else None
    p30 = field(thirty, "total_pct") if thirty is not None else None
    if p0 is None or p30 is None:
        return {
            "text": "Not enough priced trades to judge this wallet.",
            "tone": "muted",
        }
    if fidelity_pct is not None and abs(p0) <= fidelity_pct + 0.05:
        if p30 < 0:
            return {
                "text": "No measurable edge at 0s; negative by 30s.",
                "tone": "warn",
            }
        return {
            "text": "No measurable edge at 0s; still not negative at 30s.",
            "tone": "muted",
        }
    if p0 <= 0 and p30 <= 0:
        return {
            "text": "Copying this wallet is unprofitable even at 0s.",
            "tone": "bad",
        }
    if p0 > 0 and p30 < 0:
        return {
            "text": "Copying this wallet 30s late turns its edge negative.",
            "tone": "bad",
        }
    if p0 <= 0 and p30 > 0:
        return {
            "text": "Unprofitable at 0s but positive at 30s; inspect the common set.",
            "tone": "warn",
        }
    if p30 <= p0 * 0.5:
        return {
            "text": "Still profitable at 30s delay, but loses half its edge or more.",
            "tone": "warn",
        }
    if p30 < p0 * 0.9:
        return {
            "text": "Still profitable at 30s delay, but loses part of its edge.",
            "tone": "warn",
        }
    return {
        "text": "Still profitable at 30s delay, with most of its edge intact.",
        "tone": "good",
    }


def result_to_dict(
    result: DelayResult, *, include_fills: bool = True
) -> dict[str, Any]:
    data = asdict(result)
    data["open_pools"] = sorted(result.open_pools)
    if not include_fills:
        data.pop("fills", None)
    return data


def analyze_wallet(
    client: CoinGeckoClient,
    wallet: str,
    options: AnalyzeOptions | None = None,
    *,
    now_ts: int | None = None,
    on_stage: Callable[[str], None] | None = None,
) -> Analysis:
    options = options or AnalyzeOptions()
    wallet = (wallet or "").strip()
    if not is_solana_address(wallet):
        raise ValueError("That does not look like a Solana wallet address.")

    def stage(name: str) -> None:
        if on_stage:
            on_stage(name)

    deadline = options.deadline_monotonic

    def check_deadline() -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("Token scan time cap reached.")

    check_deadline()
    stats_before = client.stats()
    now = int(now_ts if now_ts is not None else time.time())
    # Bucket the analysis clock so repeated calls within a minute share cache
    # keys and a rolling window cannot drift between requests.
    now -= now % 60
    start = now - options.days * 86400
    warnings: list[str] = []

    stage("trades")
    check_deadline()
    trade_result = client.wallet_trades(
        wallet,
        start,
        now,
        token=options.token_filter,
        per_page=300,
        max_pages=options.max_fetch_pages,
    )
    window_complete = bool(trade_result.notes.get("complete", True))
    if trade_result.stale:
        warnings.append("Some trade pages came from the stale cache.")

    bot = detect_bot(events_from_trades(trade_result.data))
    bot["source"] = "trades fetched for this window"

    parsed: list[tuple[int, dict[str, Any]]] = []
    for attributes in trade_result.data:
        ts = parse_timestamp(attributes.get("block_timestamp"))
        pool = attributes.get("pool_address")
        if ts is None or not pool:
            continue
        parsed.append((ts, attributes))
    parsed.sort(key=lambda item: item[0])
    trades_fetched = len(parsed)

    if not window_complete:
        warnings.append(
            f"Only the newest {trades_fetched} trades were fetched "
            f"({options.max_fetch_pages} pages); the window may contain more."
        )

    kept = parsed[-options.max_trades :]
    dropped_trade_cap = trades_fetched - len(kept)

    pool_counts = Counter(attributes["pool_address"] for _, attributes in kept)
    dropped_pool_cap = 0
    if len(pool_counts) > options.max_pools:
        busiest = {pool for pool, _ in pool_counts.most_common(options.max_pools)}
        before = len(kept)
        kept = [
            (ts, attributes)
            for ts, attributes in kept
            if attributes["pool_address"] in busiest
        ]
        dropped_pool_cap = before - len(kept)
        warnings.append(
            f"Skipped {dropped_pool_cap} trades in pools beyond the busiest "
            f"{options.max_pools} (MAX_POOLS)."
        )

    pools = sorted({attributes["pool_address"] for _, attributes in kept})

    stage("pools")
    pool_meta: dict[str, PoolMeta] = {}
    for pool in pools:
        check_deadline()
        try:
            info = client.pool_info(pool)
        except CGError as exc:
            if exc.status in (401, 403):
                raise
            warnings.append(f"Pool {pool} skipped: upstream error.")
            continue
        meta = _parse_pool(pool, info.data)
        if meta is None:
            warnings.append(f"Pool {pool} skipped: missing base token metadata.")
            continue
        pool_meta[pool] = meta

    quote_base_pools = {
        pool for pool, meta in pool_meta.items() if meta.base_mint in QUOTE_MINTS
    }
    if quote_base_pools:
        warnings.append(
            f"Skipped pools whose base token is a quote asset (SOL/USDC/USDT): "
            f"{len(quote_base_pools)} pool(s). The copier would follow the quote "
            "leg, not the token the wallet traded."
        )

    trades: list[Trade] = []
    skipped_unpriced = 0
    skipped_quote_base = 0
    for ts, attributes in kept:
        if attributes["pool_address"] in quote_base_pools:
            skipped_quote_base += 1
            continue
        meta = pool_meta.get(attributes["pool_address"])
        size_cap: float | None = None
        if meta is not None:
            size_cap = size_cap_for(
                options.size_usd,
                meta.liquidity,
                options.max_size_fraction,
                options.max_impact,
            )
        trade = _normalize_trade(ts, attributes, meta, size_cap) if meta else None
        if trade is None:
            skipped_unpriced += 1
            continue
        trades.append(trade)
    if skipped_unpriced:
        warnings.append(f"Dropped {skipped_unpriced} trades without a usable USD price.")

    if dropped_trade_cap:
        warnings.append(
            f"Analyzed the newest {options.max_trades} of {trades_fetched} trades (MAX_TRADES)."
        )

    # Candle budget: keep the newest suffix of trades whose merged windows fit.
    window_s = max(options.delays) + options.lookahead_s
    if options.max_candle_chunks > 0:
        original = len(trades)
        bounds = _largest_fitting_suffix(trades, window_s, options.max_candle_chunks)
        if bounds > 0:
            trades = trades[bounds:]
            warnings.append(
                f"Candle budget (MAX_CANDLE_CHUNKS={options.max_candle_chunks}) limited "
                f"the analysis to the newest {len(trades)} of {original} trades."
            )
    dropped_chunk_cap = (
        trades_fetched
        - len(trades)
        - dropped_pool_cap
        - dropped_trade_cap
        - skipped_unpriced
        - skipped_quote_base
    )
    dropped_chunk_cap = max(0, dropped_chunk_cap)

    chunks_by_pool: dict[str, set[int]] = defaultdict(set)
    for trade in trades:
        first = trade.ts // SECOND_CHUNK
        last = (trade.ts + window_s) // SECOND_CHUNK
        chunks_by_pool[trade.pool].update(range(first, last + 1))

    stage("candles")
    series: dict[str, PriceSeries] = {}
    for pool, chunks in chunks_by_pool.items():
        check_deadline()
        result = client.ohlcv_chunks(pool, chunks, now_ts=now)
        if result.stale:
            warnings.append(f"Pool {pool} candles came from the stale cache.")
        series[pool] = PriceSeries(pool, result.data)

    liquidity = {pool: meta.liquidity for pool, meta in pool_meta.items()}
    config = ReplayConfig(
        size_usd=options.size_usd,
        fee=options.fee,
        lookahead_s=options.lookahead_s,
        carry_max_s=options.lookahead_s,
        max_size_fraction=options.max_size_fraction,
        max_impact=options.max_impact,
    )

    trades.sort(key=lambda trade: trade.ts)

    stage("replay")
    check_deadline()
    full_results = replay_all(trades, series, liquidity, options.delays, config)

    open_pools: set[str] = set()
    for result in full_results:
        open_pools.update(result.open_pools)
    marks: dict[str, float] = {}
    mark_ages: dict[str, float] = {}
    for pool in sorted(open_pools):
        check_deadline()
        try:
            latest = client.ohlcv(pool, limit=1, include_empty_intervals=False, _ttl=0.0)
        except CGError as exc:
            if exc.status in (401, 403):
                raise
            warnings.append(f"Could not fetch a current mark for {pool}: upstream error.")
            continue
        rows = latest.data or []
        if rows:
            marks[pool] = float(rows[0][4])
            try:
                mark_ts = int(rows[0][0])
            except (TypeError, ValueError, IndexError):
                mark_ts = None
            if mark_ts is not None:
                mark_ages[pool] = float(max(0, now - mark_ts))
    if marks:
        full_results = replay_all(
            trades, series, liquidity, options.delays, config, marks, mark_ages
        )

    by_delay = {result.delay: result for result in full_results}
    usable_delays: list[int] = []
    for delay in sorted(options.delays):
        if by_delay[delay].coverage_pct < MIN_COMMON_COVERAGE:
            break
        usable_delays.append(delay)

    common_indices: set[int] | None = None
    for delay in usable_delays:
        priced_indices = {
            fill.trade_index
            for fill in by_delay[delay].fills
            if fill.price_status != "unpriced"
        }
        common_indices = (
            priced_indices
            if common_indices is None
            else common_indices & priced_indices
        )
    common_indices = common_indices or set()

    if usable_delays and common_indices:
        common_trades = [trades[index] for index in sorted(common_indices)]
        results = replay_all(
            common_trades, series, liquidity, usable_delays, config, marks, mark_ages
        )
        outlier, ex_results = _outlier_curve(
            common_trades, results, marks, series, liquidity, config, mark_ages
        )
    else:
        common_trades = []
        results = []
        outlier = None
        ex_results = []
        warnings.append(
            "No trade was priced at every delay; the common-set curve is empty."
        )

    marking = {
        "method": "latest 1-second pool candle at analysis time",
        "as_of": now,
        "prices": {pool: price for pool, price in sorted(marks.items())},
        "ages": {pool: age for pool, age in sorted(mark_ages.items())},
        "stale_threshold_s": MARK_STALE_S,
    }
    if outlier and (outlier.get("share") or 0) > 0.5 and ex_results:
        robust_curve = ex_results
        basis = "ex_top"
    else:
        robust_curve = results
        basis = "raw"
    robust_half_life = alpha_half_life_robust(robust_curve)
    robust_bracket = alpha_half_life_bracket(robust_curve)
    robust_base = robust_curve[0].total_usd if robust_curve else None
    api = client.stats_delta(stats_before)
    return Analysis(
        wallet=wallet,
        network=client.settings.network,
        analyzed_at=datetime.fromtimestamp(now, tz=timezone.utc).isoformat(timespec="seconds"),
        window_start=start,
        window_end=now,
        options=options,
        trades_fetched=trades_fetched,
        window_complete=window_complete,
        trades_analyzed=len(trades),
        first_trade_ts=trades[0].ts if trades else None,
        last_trade_ts=trades[-1].ts if trades else None,
        dropped_trade_cap=dropped_trade_cap,
        dropped_pool_cap=dropped_pool_cap,
        dropped_chunk_cap=dropped_chunk_cap,
        dropped_unpriced=skipped_unpriced,
        dropped_quote_base=skipped_quote_base,
        pools_analyzed=len(series),
        results=results,
        results_full=full_results,
        common_delays=tuple(usable_delays),
        common_trades=len(common_trades),
        half_life_s=alpha_half_life(results),
        half_life_robust_s=robust_half_life,
        half_life_bracket_s=robust_bracket,
        half_life_basis=basis,
        half_life_robust_base_usd=robust_base,
        api=api,
        warnings=warnings,
        marking=marking,
        bot=bot,
        outlier=outlier,
        results_ex_top=ex_results,
    )


def _outlier_curve(
    trades: list[Trade],
    results: list[DelayResult],
    marks: dict[str, float],
    series: dict[str, PriceSeries],
    liquidity: dict[str, PoolLiquidity],
    config: ReplayConfig,
    mark_ages: dict[str, float] | None = None,
) -> tuple[dict[str, Any] | None, list[DelayResult]]:
    """Find the largest positive jump between delays and the trade driving it.

    A jump is only reported when one trade explains at least half of it. The
    same trade set minus that trade is replayed for the comparison curve.
    """
    if len(trades) < 3 or len(results) < 2:
        return None, []

    by_delay = {result.delay: result for result in results}
    delays = sorted(by_delay)
    best_pair: tuple[float, int, int] | None = None
    for previous_delay, delay in zip(delays, delays[1:]):
        jump = by_delay[delay].total_usd - by_delay[previous_delay].total_usd
        if jump > 0 and (best_pair is None or jump > best_pair[0]):
            best_pair = (jump, previous_delay, delay)
    if best_pair is None:
        return None, []

    jump, previous_delay, delay = best_pair
    previous = by_delay[previous_delay]
    current = by_delay[delay]

    contributions: dict[int, float] = {}
    previous_buys = {fill.trade_index: fill for fill in previous.fills if fill.side == "buy"}
    current_buys = {fill.trade_index: fill for fill in current.fills if fill.side == "buy"}
    for index, fill in current_buys.items():
        earlier = previous_buys.get(index)
        mark = marks.get(fill.pool)
        if earlier is None or mark is None:
            continue
        contributions[index] = (fill.tokens - earlier.tokens) * mark

    previous_sells = {fill.trade_index: fill for fill in previous.fills if fill.side == "sell"}
    current_sells = {fill.trade_index: fill for fill in current.fills if fill.side == "sell"}
    for index, fill in current_sells.items():
        earlier = previous_sells.get(index)
        if (
            earlier is None
            or fill.realized_usd is None
            or earlier.realized_usd is None
        ):
            continue
        contributions[index] = fill.realized_usd - earlier.realized_usd

    if not contributions:
        return None, []
    index, contribution = max(contributions.items(), key=lambda item: abs(item[1]))
    if abs(contribution) < jump * 0.5:
        return None, []

    fill = next(
        (item for item in current.fills if item.trade_index == index), None
    )
    metadata = {
        "trade_index": index,
        "delay": delay,
        "previous_delay": previous_delay,
        "jump_usd": jump,
        "contribution_usd": contribution,
        "share": abs(contribution) / jump,
        "ts": fill.ts if fill else None,
        "pool": fill.pool if fill else None,
        "token": fill.token if fill else None,
        "side": fill.side if fill else None,
    }
    remaining = [trade for position, trade in enumerate(trades) if position != index]
    ex_results = replay_all(
        remaining, series, liquidity, delays, config, marks, mark_ages
    )
    return metadata, ex_results


def _largest_fitting_suffix(
    trades: list[Trade], window_s: int, max_chunks: int
) -> int:
    """Smallest start index whose merged windows fit in max_chunks."""

    def chunks_needed(start: int) -> set[int]:
        chunks: set[int] = set()
        for trade in trades[start:]:
            chunks.update(
                range(trade.ts // SECOND_CHUNK, (trade.ts + window_s) // SECOND_CHUNK + 1)
            )
        return chunks

    if len(chunks_needed(0)) <= max_chunks:
        return 0
    low, high = 0, len(trades)
    while low < high:
        middle = (low + high) // 2
        if len(chunks_needed(middle)) <= max_chunks:
            high = middle
        else:
            low = middle + 1
    return low


def _number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_pool(pool: str, payload: Any) -> PoolMeta | None:
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    attributes = data.get("attributes") or {}
    relationships = data.get("relationships") or {}
    base_ref = ((relationships.get("base_token") or {}).get("data") or {}).get("id") or ""
    if not isinstance(base_ref, str) or "_" not in base_ref:
        return None
    base_mint = base_ref.split("_", 1)[1]

    included = payload.get("included") or []
    symbol = ""
    for item in included:
        if not isinstance(item, dict):
            continue
        if item.get("id") == base_ref:
            symbol = str((item.get("attributes") or {}).get("symbol") or "")
            break

    reserve = _number(attributes.get("reserve_in_usd")) or 0.0
    base_liquidity = _number(attributes.get("base_token_liquidity_usd"))
    quote_liquidity = _number(attributes.get("quote_token_liquidity_usd"))
    return PoolMeta(
        address=pool,
        base_mint=base_mint,
        base_symbol=symbol,
        liquidity=PoolLiquidity(
            reserve_usd=reserve,
            base_liquidity_usd=base_liquidity,
            quote_liquidity_usd=quote_liquidity,
        ),
        name=str(attributes.get("name") or ""),
    )


def _normalize_trade(
    ts: int,
    attributes: dict[str, Any],
    meta: PoolMeta,
    size_cap_usd: float | None = None,
) -> Trade | None:
    from_token = str(attributes.get("from_token_address") or "")
    to_token = str(attributes.get("to_token_address") or "")
    base = meta.base_mint

    if to_token == base and from_token != base:
        side = "buy"
        price = _number(attributes.get("price_to_in_usd"))
        amount = _number(attributes.get("to_token_amount")) or 0.0
        token = base
    elif from_token == base and to_token != base:
        side = "sell"
        price = _number(attributes.get("price_from_in_usd"))
        amount = _number(attributes.get("from_token_amount")) or 0.0
        token = base
    else:
        kind = attributes.get("kind")
        if kind == "buy" and to_token:
            side = "buy"
            price = _number(attributes.get("price_to_in_usd"))
            amount = _number(attributes.get("to_token_amount")) or 0.0
            token = to_token
        elif kind == "sell" and from_token:
            side = "sell"
            price = _number(attributes.get("price_from_in_usd"))
            amount = _number(attributes.get("from_token_amount")) or 0.0
            token = from_token
        else:
            return None

    if price is None or price <= 0:
        return None
    return Trade(
        ts=ts,
        pool=meta.address,
        token=token,
        side=side,
        price_usd=price,
        amount=amount,
        usd=_number(attributes.get("volume_in_usd")) or 0.0,
        symbol=meta.base_symbol,
        size_cap_usd=size_cap_usd if side == "buy" else None,
    )
