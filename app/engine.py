"""Delay replay engine.

Replays a wallet's DEX trades at a copier delay against 1-second pool candles.

Price rule (as specified): the copier gets the close of the FIRST candle whose
timestamp is >= trade_time + delay, bounded by ``lookahead_s``. If no such
candle exists, the last close before that moment is carried forward (bounded by
``carry_max_s``) and the fill is flagged. If neither exists, the trade is
unpriced and excluded from PnL.

Costs: a configurable fee plus a constant-product impact estimate from pool
liquidity. For a buy of Δ USD into a quote reserve x, the average price is
``P * (1 + Δ/x)``; for a sell of Δ USD against a base reserve y it is
``P * (1 - Δ/(y+Δ))``. Buys pay the price up, sells receive the price down.
Fees are added separately.

A per-trade buy is capped by two independent guards: ``max_size_fraction`` of
the pool's total USD reserve (1% by default) and ``max_impact`` of the input
side's depth (0.5% by default, i.e. size ≤ 0.5% of the side reserve). The
second guard matters for shallow quote sides: a $1,000 buy into a $4,000 SOL
reserve would otherwise show ~20% impact. Fills are flagged ``size_capped``.

Sells are proportional: the wallet's own inventory of a token is tracked from
its buys inside the window, and the copier sells the same fraction of its FIFO
lots. When that inventory is unknown (the wallet sold a token it did not buy
in the window, or the amount is missing) the fraction is clamped to 1 and
flagged.

Positions: buys open FIFO lots per token; sells consume the oldest lots. Any
sell larger than the position is capped and flagged. Open lots are marked at
the supplied mark price, else at the last candle we have for their pool.

All percentages in results are 0-100. PnL is None when no trade was priced,
never 0: an unpriced point is unknown, not break-even. ``coverage_pct`` says
what share of trades were priced at that delay.

Fidelity compares our delay-0 simulated fill (candle close plus fee and the
copier's impact) with the wallet's actual fill from the trade record.
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence


@dataclass(frozen=True)
class Trade:
    ts: int
    pool: str
    token: str
    side: str  # "buy" | "sell"
    price_usd: float
    amount: float = 0.0
    usd: float = 0.0
    symbol: str = ""
    size_cap_usd: float | None = None


@dataclass(frozen=True)
class PoolLiquidity:
    reserve_usd: float
    base_liquidity_usd: float | None = None
    quote_liquidity_usd: float | None = None

    def reserve_for(self, side: str) -> float:
        """USD depth of the side the trade inputs into.

        One-sided pools (common for fresh bonding-curve tokens) can report a
        dust quote balance while the base side holds real value. Using that
        dust as depth gives absurd fills, so a side under 1% of the pool's
        total USD reserve falls back to the total reserve.
        """
        total = float(self.reserve_usd or 0.0)
        side_value = (
            self.quote_liquidity_usd if side == "buy" else self.base_liquidity_usd
        )
        if side_value is not None and side_value > 0:
            if total <= 0 or side_value >= total * 0.01:
                return float(side_value)
        return total


@dataclass(frozen=True)
class ReplayConfig:
    size_usd: float = 1000.0
    fee: float = 0.003
    lookahead_s: int = 60
    carry_max_s: int = 60
    max_size_fraction: float = 0.01
    max_impact: float = 0.005

    def __post_init__(self) -> None:
        if self.size_usd <= 0:
            raise ValueError("size_usd must be positive.")
        if not 0.0 <= self.fee < 1.0:
            raise ValueError("fee must be in [0, 1).")
        if self.lookahead_s < 0 or self.carry_max_s < 0:
            raise ValueError("lookahead_s and carry_max_s must be >= 0.")
        if not 0.0 <= self.max_size_fraction <= 1.0:
            raise ValueError("max_size_fraction must be in [0, 1].")
        if not 0.0 <= self.max_impact <= 1.0:
            raise ValueError("max_impact must be in [0, 1].")


class PriceSeries:
    """Sorted (timestamp, close) closes for one pool."""

    def __init__(self, pool: str, candles: Iterable[Sequence[Any]]) -> None:
        closes: dict[int, float] = {}
        for row in candles:
            if not row:
                continue
            ts = int(row[0])
            close = float(row[4] if len(row) >= 5 else row[1])
            if close > 0:
                closes[ts] = close
        ordered = sorted(closes.items())
        self.pool = pool
        self.timestamps = [ts for ts, _ in ordered]
        self.closes = [close for _, close in ordered]

    def __len__(self) -> int:
        return len(self.timestamps)

    def at_or_after(self, target: int, max_ts: int) -> tuple[int, float] | None:
        index = bisect.bisect_left(self.timestamps, target)
        if index < len(self.timestamps) and self.timestamps[index] <= max_ts:
            return self.timestamps[index], self.closes[index]
        return None

    def before(self, target: int, min_ts: int) -> tuple[int, float] | None:
        index = bisect.bisect_left(self.timestamps, target) - 1
        if index >= 0 and self.timestamps[index] >= min_ts:
            return self.timestamps[index], self.closes[index]
        return None

    def last(self) -> tuple[int, float] | None:
        if not self.timestamps:
            return None
        return self.timestamps[-1], self.closes[-1]


@dataclass
class ReplayedTrade:
    ts: int
    target_ts: int
    pool: str
    token: str
    symbol: str
    side: str
    actual_price: float
    market_price: float | None
    effective_price: float | None
    candle_ts: int | None
    lag_s: int | None
    price_status: str  # candle | carried | unpriced
    impact: float
    fee: float
    slippage_pct: float | None
    trade_index: int = -1
    size_usd: float | None = None
    tokens: float | None = None
    cost_usd: float | None = None
    proceeds_usd: float | None = None
    realized_usd: float | None = None
    reserve_usd: float = 0.0
    flags: list[str] = field(default_factory=list)


# A mark older than this is flagged stale; an exit reserve below this cannot
# absorb a meaningful sell and is flagged illiquid.
MARK_STALE_S = 300
MIN_EXIT_LIQUIDITY_USD = 100.0


@dataclass
class DelayResult:
    delay: int
    realized_usd: float
    unrealized_usd: float
    total_usd: float
    unrealized_net_usd: float
    total_net_usd: float
    total_net_pct: float | None
    stale_marks: int
    illiquid_exits: int
    invested_usd: float
    total_pct: float | None
    trades_total: int
    trades_priced: int
    coverage_pct: float
    carried: int
    unpriced: int
    carried_pct: float
    closed: int
    wins: int
    win_rate_pct: float | None
    open_positions: int
    size_capped: int
    lag_median_s: float | None
    lag_p90_s: float | None
    fidelity_median_error_pct: float | None
    fidelity_samples: int
    open_pools: set[str]
    fills: list[ReplayedTrade]


@dataclass
class _Lot:
    tokens: float
    cost_per_token: float
    ts: int
    pool: str


def size_cap_for(
    size_usd: float,
    liquidity: PoolLiquidity | None,
    max_size_fraction: float,
    max_impact: float,
) -> float:
    """The largest buy the copier may place in this pool.

    Shared by the analyzer (which freezes the cap into each Trade) and the
    replay engine (which recomputes it when a Trade carries no cap), so both
    paths cannot drift apart.
    """
    if liquidity is None:
        return size_usd
    cap = size_usd
    total_reserve = float(liquidity.reserve_usd or 0.0)
    side_reserve = liquidity.reserve_for("buy")
    if max_size_fraction > 0 and total_reserve > 0:
        cap = min(cap, total_reserve * max_size_fraction)
    if max_impact > 0 and side_reserve > 0:
        cap = min(cap, side_reserve * max_impact)
    return cap


def price_impact(size_usd: float, reserve_usd: float, side: str = "buy") -> float:
    """Constant-product impact for the copier's own size.

    Buy: average price = P * (1 + Δ/x)  -> impact = Δ/x.
    Sell: average price = P * (1 - Δ/(y+Δ)) -> impact = Δ/(y+Δ).
    """
    if reserve_usd <= 0 or size_usd <= 0:
        return 0.0
    if side == "sell":
        return size_usd / (reserve_usd + size_usd)
    return size_usd / reserve_usd


def resolve_price(
    series: PriceSeries | None,
    target_ts: int,
    config: ReplayConfig,
) -> tuple[int, float, str, int] | None:
    if series is None or len(series) == 0:
        return None
    after = series.at_or_after(target_ts, target_ts + config.lookahead_s)
    if after is not None:
        return after[0], after[1], "candle", after[0] - target_ts
    before = series.before(target_ts, target_ts - config.carry_max_s)
    if before is not None:
        return before[0], before[1], "carried", target_ts - before[0]
    return None


def _consume(lots: deque[_Lot], tokens: float) -> float:
    remaining = tokens
    cost = 0.0
    while remaining > 1e-12 and lots:
        lot = lots[0]
        take = min(lot.tokens, remaining)
        cost += take * lot.cost_per_token
        lot.tokens -= take
        remaining -= take
        if lot.tokens <= 1e-12:
            lots.popleft()
    return cost


def replay(
    trades: Sequence[Trade],
    series: Mapping[str, PriceSeries],
    liquidity: Mapping[str, PoolLiquidity] | None = None,
    delay: int = 0,
    config: ReplayConfig | None = None,
    marks: Mapping[str, float] | None = None,
    mark_ages: Mapping[str, float] | None = None,
) -> DelayResult:
    if delay < 0:
        raise ValueError("delay must be >= 0.")
    config = config or ReplayConfig()
    liquidity = liquidity or {}
    marks = marks or {}
    mark_ages = mark_ages or {}

    ordered = sorted(trades, key=lambda trade: trade.ts)
    lots: dict[str, deque[_Lot]] = defaultdict(deque)
    wallet_inventory: dict[str, float] = defaultdict(float)
    fills: list[ReplayedTrade] = []

    realized = 0.0
    invested = 0.0
    priced = 0
    carried = 0
    unpriced = 0
    closed = 0
    wins = 0
    size_capped_count = 0

    for trade_index, trade in enumerate(ordered):
        if trade.side not in {"buy", "sell"}:
            raise ValueError(f"Unsupported side {trade.side!r}.")

        flags: list[str] = []
        fraction = 1.0
        if trade.side == "buy":
            wallet_inventory[trade.token] += max(trade.amount, 0.0)
        else:
            held_by_wallet = wallet_inventory.get(trade.token, 0.0)
            sold_amount = max(trade.amount, 0.0)
            if held_by_wallet <= 1e-12 or sold_amount <= 0.0:
                flags.append("fraction_unknown")
            else:
                fraction = sold_amount / held_by_wallet
                if fraction > 1.0 + 1e-9:
                    fraction = 1.0
                    flags.append("fraction_clamped")
            wallet_inventory[trade.token] = max(0.0, held_by_wallet - sold_amount)

        target_ts = trade.ts + delay
        found = resolve_price(series.get(trade.pool), target_ts, config)
        if found is None:
            unpriced += 1
            fills.append(
                ReplayedTrade(
                    ts=trade.ts,
                    target_ts=target_ts,
                    pool=trade.pool,
                    token=trade.token,
                    symbol=trade.symbol,
                    side=trade.side,
                    actual_price=trade.price_usd,
                    market_price=None,
                    effective_price=None,
                    candle_ts=None,
                    lag_s=None,
                    price_status="unpriced",
                    impact=0.0,
                    fee=config.fee,
                    slippage_pct=None,
                    trade_index=trade_index,
                    flags=flags + ["no_candle"],
                )
            )
            continue

        candle_ts, market_price, status, lag = found

        pool_liquidity = liquidity.get(trade.pool)
        reserve = pool_liquidity.reserve_for(trade.side) if pool_liquidity else 0.0
        if pool_liquidity is None or reserve <= 0:
            # No current depth on the side this fill needs. That is a rug or a
            # dead pool, not a zero-impact trade: mark it unpriced so coverage
            # and the common set exclude it instead of pricing a phantom fill.
            unpriced += 1
            fills.append(
                ReplayedTrade(
                    ts=trade.ts,
                    target_ts=target_ts,
                    pool=trade.pool,
                    token=trade.token,
                    symbol=trade.symbol,
                    side=trade.side,
                    actual_price=trade.price_usd,
                    market_price=market_price,
                    effective_price=None,
                    candle_ts=candle_ts,
                    lag_s=None,
                    price_status="unpriced",
                    impact=0.0,
                    fee=config.fee,
                    slippage_pct=None,
                    trade_index=trade_index,
                    flags=flags + ["no_liquidity"],
                )
            )
            continue

        priced += 1
        if status == "carried":
            carried += 1
            flags.append("carried_price")

        if trade.side == "buy":
            size_usd = config.size_usd
            if trade.size_cap_usd is not None:
                size_usd = min(size_usd, trade.size_cap_usd)
            else:
                size_usd = size_cap_for(
                    config.size_usd,
                    pool_liquidity,
                    config.max_size_fraction,
                    config.max_impact,
                )
            if size_usd < config.size_usd - 1e-9:
                flags.append("size_capped")
                size_capped_count += 1
            impact = price_impact(size_usd, reserve, "buy")
            rate = config.fee + impact
            effective = market_price * (1.0 + rate)
            tokens = size_usd / effective
            invested += size_usd
            lots[trade.token].append(
                _Lot(
                    tokens=tokens,
                    cost_per_token=size_usd / tokens,
                    ts=trade.ts,
                    pool=trade.pool,
                )
            )
            fill = ReplayedTrade(
                ts=trade.ts,
                target_ts=target_ts,
                pool=trade.pool,
                token=trade.token,
                symbol=trade.symbol,
                side=trade.side,
                actual_price=trade.price_usd,
                market_price=market_price,
                effective_price=effective,
                candle_ts=candle_ts,
                lag_s=lag,
                price_status=status,
                impact=impact,
                fee=config.fee,
                slippage_pct=rate * 100.0,
                trade_index=trade_index,
                size_usd=size_usd,
                tokens=tokens,
                cost_usd=size_usd,
                reserve_usd=reserve,
                flags=flags,
            )
        else:
            available = sum(lot.tokens for lot in lots[trade.token])
            sold = available * fraction
            sale_usd = sold * market_price
            impact = price_impact(sale_usd, reserve, "sell")
            rate = config.fee + impact
            effective = market_price * (1.0 - min(rate, 0.5))
            if available <= 1e-12:
                flags.append("no_inventory")
                sold = 0.0
                cost_basis = 0.0
                proceeds = 0.0
                pnl = 0.0
            else:
                cost_basis = _consume(lots[trade.token], sold)
                proceeds = sold * effective
                pnl = proceeds - cost_basis
                realized += pnl
                closed += 1
                if pnl > 0:
                    wins += 1
            fill = ReplayedTrade(
                ts=trade.ts,
                target_ts=target_ts,
                pool=trade.pool,
                token=trade.token,
                symbol=trade.symbol,
                side=trade.side,
                actual_price=trade.price_usd,
                market_price=market_price,
                effective_price=effective,
                candle_ts=candle_ts,
                lag_s=lag,
                price_status=status,
                impact=impact,
                fee=config.fee,
                slippage_pct=rate * 100.0,
                trade_index=trade_index,
                size_usd=sale_usd,
                tokens=sold,
                cost_usd=cost_basis,
                proceeds_usd=proceeds,
                realized_usd=pnl,
                reserve_usd=reserve,
                flags=flags,
            )

        fills.append(fill)

    unrealized = 0.0
    unrealized_net = 0.0
    stale_marks = 0
    illiquid_exits = 0
    open_positions = 0
    open_pools: set[str] = set()
    for queue in lots.values():
        for lot in queue:
            if lot.tokens <= 1e-9:
                continue
            mark = marks.get(lot.pool)
            if mark is None:
                pool_series = series.get(lot.pool)
                last = pool_series.last() if pool_series else None
                mark = last[1] if last else None
            if mark is not None:
                gross = lot.tokens * mark - lot.tokens * lot.cost_per_token
                unrealized += gross
                # Net of the exit the copier would actually pay: fee plus
                # constant-product impact on the sell side. A pool with no
                # current sell depth is flagged, not silently priced at zero
                # impact.
                value = lot.tokens * mark
                pool_liquidity = liquidity.get(lot.pool)
                reserve = (
                    pool_liquidity.reserve_for("sell") if pool_liquidity else 0.0
                )
                if reserve <= 0 or reserve < MIN_EXIT_LIQUIDITY_USD:
                    illiquid_exits += 1
                    impact = 0.0
                else:
                    impact = price_impact(value, reserve, "sell")
                rate = config.fee + impact
                proceeds = value * (1.0 - min(rate, 0.5))
                unrealized_net += proceeds - lot.tokens * lot.cost_per_token
                age = mark_ages.get(lot.pool)
                if age is not None and age > MARK_STALE_S:
                    stale_marks += 1
            open_positions += 1
            open_pools.add(lot.pool)

    fidelity_errors: list[float] = []
    if delay == 0:
        for fill in fills:
            if (
                fill.price_status == "candle"
                and fill.effective_price
                and fill.actual_price > 0
            ):
                fidelity_errors.append(
                    abs(fill.effective_price - fill.actual_price)
                    / fill.actual_price
                    * 100.0
                )

    lags = sorted(fill.lag_s for fill in fills if fill.lag_s is not None)
    lag_median = statistics.median(lags) if lags else None
    lag_p90 = lags[max(0, math.ceil(len(lags) * 0.9) - 1)] if lags else None

    total = realized + unrealized
    total_net = realized + unrealized_net
    return DelayResult(
        delay=delay,
        realized_usd=realized,
        unrealized_usd=unrealized,
        total_usd=total,
        unrealized_net_usd=unrealized_net,
        total_net_usd=total_net,
        total_net_pct=(total_net / invested * 100.0) if invested > 0 else None,
        stale_marks=stale_marks,
        illiquid_exits=illiquid_exits,
        invested_usd=invested,
        total_pct=(total / invested * 100.0) if invested > 0 else None,
        trades_total=len(ordered),
        trades_priced=priced,
        coverage_pct=(priced / len(ordered) * 100.0) if ordered else 0.0,
        carried=carried,
        unpriced=unpriced,
        carried_pct=(carried / priced * 100.0) if priced else 0.0,
        closed=closed,
        wins=wins,
        win_rate_pct=(wins / closed * 100.0) if closed else None,
        open_positions=open_positions,
        size_capped=size_capped_count,
        lag_median_s=float(lag_median) if lag_median is not None else None,
        lag_p90_s=float(lag_p90) if lag_p90 is not None else None,
        fidelity_median_error_pct=(
            statistics.median(fidelity_errors) if fidelity_errors else None
        ),
        fidelity_samples=len(fidelity_errors),
        open_pools=open_pools,
        fills=fills,
    )


def replay_all(
    trades: Sequence[Trade],
    series: Mapping[str, PriceSeries],
    liquidity: Mapping[str, PoolLiquidity] | None,
    delays: Iterable[int],
    config: ReplayConfig | None = None,
    marks: Mapping[str, float] | None = None,
    mark_ages: Mapping[str, float] | None = None,
) -> list[DelayResult]:
    return [
        replay(trades, series, liquidity, delay, config, marks, mark_ages)
        for delay in sorted({int(delay) for delay in delays})
    ]


def alpha_half_life_robust(results: Sequence[DelayResult]) -> float | None:
    """Half-life that requires the drop to hold at the next plotted delay.

    The first delay where PnL is at or below half of the 0s value is only
    accepted when the following plotted delay is also at or below half. This
    ignores a one-point dip that immediately recovers. Interpolates between the
    previous point and the accepted point.
    """
    points = sorted((result.delay, result.total_usd) for result in results)
    if len(points) < 3 or points[0][0] != 0:
        return None
    base = points[0][1]
    if base <= 0:
        return None
    half = base / 2.0
    for index in range(1, len(points) - 1):
        if points[index][1] <= half and points[index + 1][1] <= half:
            prev_delay, prev_value = points[index - 1]
            delay, value = points[index]
            if abs(value - prev_value) < 1e-12:
                return float(delay)
            return prev_delay + (half - prev_value) * (delay - prev_delay) / (
                value - prev_value
            )
    return None


def alpha_half_life_bracket(
    results: Sequence[DelayResult],
) -> dict[str, float] | None:
    """Bracketed robust half-life: the plotted delays it falls between.

    Same holding rule as :func:`alpha_half_life_robust`, but a crossing at the
    last plotted delay is still reported as a bracket (``low`` .. ``high``)
    instead of disappearing: the curve halved at or before ``high``, and no
    later point exists to confirm it stays there. ``exact`` is the linear
    interpolation inside the bracket, for a tooltip only.
    """
    points = sorted((result.delay, result.total_usd) for result in results)
    if len(points) < 2 or points[0][0] != 0:
        return None
    base = points[0][1]
    if base <= 0:
        return None
    half = base / 2.0
    for index in range(1, len(points)):
        delay, value = points[index]
        if value > half:
            continue
        prev_delay, prev_value = points[index - 1]
        if index < len(points) - 1 and points[index + 1][1] > half:
            continue  # one-point dip that recovers: not a confirmed crossing
        if abs(value - prev_value) < 1e-12:
            exact = float(delay)
        else:
            exact = prev_delay + (half - prev_value) * (delay - prev_delay) / (
                value - prev_value
            )
            exact = max(float(prev_delay), min(float(delay), exact))
        return {"low": float(prev_delay), "high": float(delay), "exact": exact}
    return None


def alpha_half_life(results: Sequence[DelayResult]) -> float | None:
    """Delay (seconds) at which half of the 0s profit is gone, interpolated.

    Returns None when there is no 0s result, no positive 0s profit, or the
    profit never halves inside the tested delays.
    """
    points = sorted((result.delay, result.total_usd) for result in results)
    if len(points) < 2 or points[0][0] != 0:
        return None
    base = points[0][1]
    if base <= 0:
        return None
    half = base / 2.0
    prev_delay, prev_value = points[0]
    for delay, value in points[1:]:
        if value <= half:
            if abs(value - prev_value) < 1e-12:
                return float(delay)
            return prev_delay + (half - prev_value) * (delay - prev_delay) / (
                value - prev_value
            )
        prev_delay, prev_value = delay, value
    return None
