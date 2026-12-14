"""Replay engine tests. Expected numbers are computed by hand in the comments."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.engine import (
    PoolLiquidity,
    PriceSeries,
    ReplayConfig,
    Trade,
    alpha_half_life,
    price_impact,
    replay,
    replay_all,
)

POOL = "pool"


def make_series(closes: list[tuple[int, float]]) -> dict[str, PriceSeries]:
    return {POOL: PriceSeries(POOL, closes)}


def make_liq(reserve: float = 100_000.0) -> dict[str, PoolLiquidity]:
    return {POOL: PoolLiquidity(reserve_usd=reserve)}


def buy(ts: int, price: float, token: str = "TOKEN", amount: float = 500.0) -> Trade:
    return Trade(ts=ts, pool=POOL, token=token, side="buy", price_usd=price, amount=amount)


def sell(ts: int, price: float, token: str = "TOKEN", amount: float = 250.0) -> Trade:
    return Trade(ts=ts, pool=POOL, token=token, side="sell", price_usd=price, amount=amount)


def test_buy_fill_math_hand_computed():
    # size 1000, fee 0.003, quote reserve 100000
    # impact = 1000 / 100000 = 0.01   (average buy price P*(1+d/x))
    # effective = 2 * (1 + 0.003 + 0.01) = 2.026
    # tokens = 1000 / 2.026 = 493.58342
    result = replay(
        [buy(1000, 2.0)],
        make_series([(1000, 2.0)]),
        make_liq(),
        delay=0,
        config=ReplayConfig(max_impact=0.0),
    )

    fill = result.fills[0]
    assert fill.effective_price == pytest.approx(2.026, abs=1e-9)
    assert fill.tokens == pytest.approx(493.58342, abs=1e-4)
    assert fill.slippage_pct == pytest.approx(1.3, abs=1e-9)
    assert fill.effective_price > fill.market_price  # buying pushes price up

    # mark at the only close (2.0): -12.83317 USD, -1.28332%
    assert result.unrealized_usd == pytest.approx(-12.83317, abs=0.01)
    assert result.total_usd == pytest.approx(-12.83317, abs=0.01)
    assert result.total_pct == pytest.approx(-1.28332, abs=1e-3)
    assert result.invested_usd == 1000.0
    assert result.open_positions == 1
    # simulated fill 2.026 vs actual 2.0 -> 1.3% model error
    assert result.fidelity_median_error_pct == pytest.approx(1.3, abs=1e-6)


def test_buy_size_is_capped_by_pool_liquidity():
    # size 1000, pool 10000: 1% total cap = 100, 0.5% impact cap = 50 -> 50
    # impact = 50 / 10000 = 0.5%, effective = 1.005
    result = replay(
        [buy(1000, 1.0)],
        make_series([(1000, 1.0)]),
        make_liq(reserve=10_000),
        delay=0,
        config=ReplayConfig(fee=0.0),
    )

    fill = result.fills[0]
    assert "size_capped" in fill.flags
    assert fill.size_usd == pytest.approx(50.0)
    assert fill.effective_price == pytest.approx(1.005)
    assert fill.tokens == pytest.approx(50.0 / 1.005)
    assert result.invested_usd == pytest.approx(50.0)
    assert result.size_capped == 1


def test_one_sided_pool_falls_back_to_total_reserve():
    # real shape of a fresh bonding-curve pool: the quote side is dust
    liquidity = {
        POOL: PoolLiquidity(
            reserve_usd=1919.59,
            base_liquidity_usd=1919.59,
            quote_liquidity_usd=2.48e-05,
        )
    }
    result = replay(
        [buy(1000, 4.78e-06)],
        make_series([(1000, 4.78e-06)]),
        liquidity,
        delay=0,
        config=ReplayConfig(fee=0.0),
    )

    fill = result.fills[0]
    # side cap: 0.5% of 1919.59 = 9.59795, impact 0.5%
    assert fill.size_usd == pytest.approx(9.59795, abs=1e-3)
    assert fill.effective_price == pytest.approx(4.78e-06 * 1.005, rel=1e-6)
    assert fill.effective_price < 1e-05


def test_one_sided_pool_fix_is_not_just_the_size_cap():
    # same dust quote side, but the 1% cap disabled: the reserve fallback alone
    # must keep the effective price in the token's scale (not ~$192)
    liquidity = {
        POOL: PoolLiquidity(
            reserve_usd=1919.59,
            base_liquidity_usd=1919.59,
            quote_liquidity_usd=2.48e-05,
        )
    }
    result = replay(
        [buy(1000, 4.78e-06)],
        make_series([(1000, 4.78e-06)]),
        liquidity,
        delay=0,
        config=ReplayConfig(fee=0.0, max_size_fraction=0.0, max_impact=0.0),
    )

    fill = result.fills[0]
    impact = 1000.0 / 1919.59
    assert fill.size_usd == 1000.0
    assert fill.effective_price == pytest.approx(4.78e-06 * (1 + impact), rel=1e-3)
    assert fill.effective_price < 1e-05


def test_deep_pool_stablecoin_buy_is_under_half_percent():
    # $1,000 USDT buy with a $1M quote side: impact 0.1%, fee 0.3% -> 0.4%
    liquidity = {
        POOL: PoolLiquidity(
            reserve_usd=2_000_000,
            base_liquidity_usd=1_000_000,
            quote_liquidity_usd=1_000_000,
        )
    }
    result = replay(
        [buy(1000, 1.0007)],
        make_series([(1000, 1.0007)]),
        liquidity,
        delay=0,
        config=ReplayConfig(),
    )

    fill = result.fills[0]
    assert fill.size_usd == 1000.0
    assert fill.impact == pytest.approx(0.001)
    assert fill.slippage_pct == pytest.approx(0.4)
    assert fill.slippage_pct < 0.5


def test_healthy_pool_uses_side_liquidity():
    liquidity = PoolLiquidity(
        reserve_usd=100_000, base_liquidity_usd=50_000, quote_liquidity_usd=50_000
    )
    assert liquidity.reserve_for("buy") == 50_000
    assert liquidity.reserve_for("sell") == 50_000


def test_size_cap_is_identical_across_delays():
    trade = Trade(
        ts=1000,
        pool=POOL,
        token="TOKEN",
        side="buy",
        price_usd=1.0,
        amount=1.0,
        size_cap_usd=50.0,
    )
    series = make_series([(1000, 1.0), (1060, 2.0)])
    zero = replay([trade], series, make_liq(reserve=10_000), 0, ReplayConfig(fee=0.0))
    thirty = replay([trade], series, make_liq(reserve=10_000), 30, ReplayConfig(fee=0.0))

    assert zero.fills[0].size_usd == pytest.approx(50.0)
    assert thirty.fills[0].size_usd == pytest.approx(50.0)
    assert zero.size_capped == 1
    assert thirty.size_capped == 1


def test_sell_is_proportional_half_position():
    # wallet bought 500, sells 250 -> fraction 0.5
    # copier has 100 tokens (size 100, price 1, no fee/impact)
    # sells 50 at 1.2 -> proceeds 60, cost 50, +10 realized; rest marked at 1.2
    result = replay(
        [buy(1000, 1.0, amount=500), sell(1100, 1.2, amount=250)],
        make_series([(1000, 1.0), (1100, 1.2)]),
        make_liq(reserve=1e12),
        delay=0,
        config=ReplayConfig(size_usd=100.0, fee=0.0),
    )

    fill = result.fills[1]
    assert fill.tokens == pytest.approx(50.0, abs=1e-6)
    assert fill.realized_usd == pytest.approx(10.0, abs=1e-4)
    assert fill.flags == []
    assert result.closed == 1
    assert result.open_positions == 1
    assert result.total_usd == pytest.approx(20.0, abs=1e-4)
    assert result.total_pct == pytest.approx(20.0, abs=1e-4)


def test_sell_fraction_clamped_when_wallet_sells_more_than_window_buys():
    # wallet sells 150 after buying 100 in the window -> fraction clamped to 1
    result = replay(
        [buy(1000, 1.0, amount=100), sell(1100, 1.0, amount=150)],
        make_series([(1000, 1.0), (1100, 1.0)]),
        make_liq(reserve=1e12),
        delay=0,
        config=ReplayConfig(size_usd=100.0, fee=0.0),
    )

    fill = result.fills[1]
    assert "fraction_clamped" in fill.flags
    assert fill.tokens == pytest.approx(100.0, abs=1e-6)
    assert result.open_positions == 0


def test_sell_fraction_unknown_when_wallet_amount_missing():
    # buy has no token amount, so wallet inventory is unknown; copier sells all
    result = replay(
        [buy(1000, 1.0, amount=0.0), sell(1100, 1.0, amount=10.0)],
        make_series([(1000, 1.0), (1100, 1.0)]),
        make_liq(reserve=1e12),
        delay=0,
        config=ReplayConfig(size_usd=100.0, fee=0.0),
    )

    fill = result.fills[1]
    assert "fraction_unknown" in fill.flags
    assert fill.tokens == pytest.approx(100.0, abs=1e-6)


def test_sell_lower_means_loss():
    # 100 tokens bought at 1.0, all sold at 0.8 with no fee -> -20
    result = replay(
        [buy(1000, 1.0, amount=100), sell(1100, 0.8, amount=100)],
        make_series([(1000, 1.0), (1100, 0.8)]),
        make_liq(reserve=1e12),
        delay=0,
        config=ReplayConfig(size_usd=100.0, fee=0.0),
    )

    assert result.realized_usd == pytest.approx(-20.0, abs=1e-4)
    assert result.total_pct == pytest.approx(-20.0, abs=1e-4)
    assert result.wins == 0
    assert result.win_rate_pct == pytest.approx(0.0)


def test_carry_forward_flags_and_reports_gap():
    # target 150, next candle 300 (outside 60s lookahead), previous at 100
    result = replay(
        [buy(150, 1.0)],
        make_series([(100, 10.0), (300, 20.0)]),
        make_liq(reserve=10_000),
        delay=0,
        config=ReplayConfig(),
    )

    fill = result.fills[0]
    assert fill.price_status == "carried"
    assert fill.candle_ts == 100
    assert fill.lag_s == 50
    assert "carried_price" in fill.flags
    assert fill.market_price == 10.0
    assert result.carried == 1
    assert result.carried_pct == pytest.approx(100.0)


def test_missing_sell_depth_makes_the_fill_unpriced():
    # a pool with no sell-side depth is a rug/dead pool, not a free trade
    zero = replay(
        [buy(1000, 2.0)],
        make_series([(1000, 2.0)]),
        make_liq(reserve=0),
        delay=0,
        config=ReplayConfig(),
    )
    fill = zero.fills[0]
    assert fill.price_status == "unpriced"
    assert "no_liquidity" in fill.flags
    assert fill.slippage_pct is None
    assert fill.effective_price is None
    assert zero.trades_priced == 0
    assert zero.coverage_pct == 0.0
    assert zero.invested_usd == 0.0

    unknown = replay(
        [buy(1000, 2.0)],
        make_series([(1000, 2.0)]),
        {},
        delay=0,
        config=ReplayConfig(),
    )
    assert unknown.fills[0].price_status == "unpriced"
    assert "no_liquidity" in unknown.fills[0].flags


def test_no_candle_before_or_after_is_unpriced_and_excluded():
    result = replay(
        [buy(150, 1.0), sell(160, 1.1)],
        make_series([(500, 10.0)]),
        make_liq(),
        delay=0,
        config=ReplayConfig(),
    )

    assert result.unpriced == 2
    assert result.trades_priced == 0
    assert result.invested_usd == 0.0
    assert result.total_usd == 0.0
    assert result.carried_pct == 0.0
    assert result.win_rate_pct is None
    assert all(fill.price_status == "unpriced" for fill in result.fills)
    # an unpriced fill has no slippage: unknown, not 0%
    assert all(fill.slippage_pct is None for fill in result.fills)
    assert all(fill.effective_price is None for fill in result.fills)


def test_lag_stats_report_median_and_p90():
    # targets 100 and 200; candles 103 and 215 -> lags 3s and 15s
    result = replay(
        [buy(100, 1.0), buy(200, 1.0)],
        make_series([(103, 1.0), (215, 1.0)]),
        make_liq(),
        delay=0,
        config=ReplayConfig(),
    )
    assert result.lag_median_s == pytest.approx(9.0)
    assert result.lag_p90_s == pytest.approx(15.0)

    # unpriced fills carry no lag and are not counted
    none = replay(
        [buy(100, 1.0)],
        make_series([]),
        make_liq(),
        delay=0,
        config=ReplayConfig(),
    )
    assert none.lag_median_s is None
    assert none.lag_p90_s is None


def test_fidelity_compares_simulated_fill_to_actual_fill():
    # simulated fills: 2.001*1.013 and 1.999*1.013 against actual 2.0
    # errors 1.3507% and 1.2493% -> median 1.3%
    result = replay(
        [buy(1000, 2.0), buy(1100, 2.0)],
        make_series([(1000, 2.001), (1100, 1.999)]),
        make_liq(),
        delay=0,
        config=ReplayConfig(max_impact=0.0),
    )

    assert result.fidelity_samples == 2
    assert result.fidelity_median_error_pct == pytest.approx(1.3, abs=1e-6)


def test_first_candle_at_or_after_target_wins():
    # candle at 999 is before the copy time; the rule picks 1003, lag 3s
    result = replay(
        [buy(1000, 5.0)],
        make_series([(999, 5.0), (1003, 6.0), (2000, 7.0)]),
        make_liq(),
        delay=0,
        config=ReplayConfig(),
    )

    fill = result.fills[0]
    assert fill.market_price == 6.0
    assert fill.candle_ts == 1003
    assert fill.lag_s == 3
    assert fill.price_status == "candle"


def test_fifo_consumes_oldest_lot_first():
    # size 300, no fee, near-zero impact
    # wallet buys 300 @1 then 150 @2 (inventory 450), sells 150 -> fraction 1/3
    # copier has 300 + 150 tokens, sells 150 (all from the @1 lot)
    # cost 150, proceeds 300 -> +150. LIFO would realize 0.
    config = ReplayConfig(size_usd=300.0, fee=0.0)
    result = replay(
        [
            buy(100, 1.0, amount=300),
            buy(110, 2.0, amount=150),
            sell(120, 2.0, amount=150),
        ],
        make_series([(100, 1.0), (110, 2.0), (120, 2.0)]),
        make_liq(reserve=1e12),
        delay=0,
        config=config,
    )

    assert result.closed == 1
    assert result.realized_usd == pytest.approx(150.0, abs=0.01)
    # 150 tokens of the first lot and all 150 of the second remain open
    assert result.open_positions == 2


def test_sell_without_inventory_is_flagged():
    result = replay(
        [sell(100, 1.0, amount=100)],
        make_series([(100, 1.0)]),
        make_liq(reserve=1e12),
        delay=0,
        config=ReplayConfig(fee=0.0),
    )

    fill = result.fills[0]
    assert "no_inventory" in fill.flags
    assert fill.tokens == 0.0
    assert result.realized_usd == 0.0
    assert result.closed == 0
    assert result.win_rate_pct is None


def test_delay_shifts_price_and_status():
    # delay 20 -> target 1020, next candle 1021 close 2.5
    result = replay(
        [buy(1000, 2.0)],
        make_series([(1000, 2.0), (1021, 2.5)]),
        make_liq(),
        delay=20,
        config=ReplayConfig(),
    )

    fill = result.fills[0]
    assert fill.target_ts == 1020
    assert fill.market_price == 2.5
    assert fill.lag_s == 1


def test_unrealized_net_charges_the_exit():
    gross = replay(
        [buy(1000, 2.0)],
        make_series([(1000, 2.0)]),
        make_liq(),
        delay=0,
        config=ReplayConfig(max_impact=0.0),
    )
    net = replay(
        [buy(1000, 2.0)],
        make_series([(1000, 2.0)]),
        make_liq(),
        delay=0,
        config=ReplayConfig(max_impact=0.0),
        marks={POOL: 2.0},
    )

    # gross: -12.83 at the mark (no sell costs). Net sells the whole lot at
    # 2.0 into a $100k reserve and pays fee + impact, so it must be worse.
    assert gross.unrealized_usd == pytest.approx(-12.83317, abs=0.01)
    assert net.unrealized_net_usd < net.unrealized_usd - 10
    assert net.unrealized_usd == pytest.approx(gross.unrealized_usd, abs=0.01)
    assert net.total_net_usd == pytest.approx(net.realized_usd + net.unrealized_net_usd)
    assert net.total_net_pct == pytest.approx(
        net.total_net_usd / net.invested_usd * 100
    )


def test_stale_mark_and_illiquid_exit_are_flagged():
    stale = replay(
        [buy(1000, 1.0)],
        make_series([(1000, 1.0)]),
        make_liq(reserve=10_000),
        delay=0,
        config=ReplayConfig(size_usd=10.0, fee=0.0, max_size_fraction=0.0, max_impact=0.0),
        marks={POOL: 1.0},
        mark_ages={POOL: 400.0},
    )
    assert stale.stale_marks == 1
    assert stale.illiquid_exits == 0

    fresh = replay(
        [buy(1000, 1.0)],
        make_series([(1000, 1.0)]),
        make_liq(reserve=10_000),
        delay=0,
        config=ReplayConfig(size_usd=10.0, fee=0.0, max_size_fraction=0.0, max_impact=0.0),
        marks={POOL: 1.0},
        mark_ages={POOL: 10.0},
    )
    assert fresh.stale_marks == 0

    illiquid = replay(
        [buy(1000, 1.0)],
        make_series([(1000, 1.0)]),
        make_liq(reserve=50),
        delay=0,
        config=ReplayConfig(size_usd=10.0, fee=0.0),
        marks={POOL: 1.0},
    )
    assert illiquid.illiquid_exits == 1
    assert illiquid.stale_marks == 0


def test_marks_override_last_close_for_unrealized():
    base = replay(
        [buy(1000, 2.0)],
        make_series([(1000, 2.0)]),
        make_liq(reserve=1e12),
        delay=0,
        config=ReplayConfig(fee=0.0, size_usd=100.0),
    )
    marked = replay(
        [buy(1000, 2.0)],
        make_series([(1000, 2.0)]),
        make_liq(reserve=1e12),
        delay=0,
        config=ReplayConfig(fee=0.0, size_usd=100.0),
        marks={POOL: 3.0},
    )

    # 50 tokens bought at 2.0, marked at 3.0 -> +50
    assert marked.unrealized_usd - base.unrealized_usd == pytest.approx(50.0, abs=1e-6)
    assert marked.unrealized_usd == pytest.approx(50.0, abs=1e-6)


def test_size_cap_helper_is_shared():
    from app.engine import size_cap_for

    liq = PoolLiquidity(reserve_usd=10_000)
    # 1% of total = 100, 0.5% of the input side = 50 -> 50
    assert size_cap_for(1000.0, liq, 0.01, 0.005) == pytest.approx(50.0)
    assert size_cap_for(1000.0, None, 0.01, 0.005) == pytest.approx(1000.0)

    result = replay(
        [buy(1000, 1.0)],
        make_series([(1000, 1.0)]),
        make_liq(reserve=10_000),
        delay=0,
        config=ReplayConfig(fee=0.0),
    )
    assert result.fills[0].size_usd == size_cap_for(
        1000.0, liq, ReplayConfig().max_size_fraction, ReplayConfig().max_impact
    )


def test_price_impact_formulas_differ_by_side():
    assert price_impact(1000.0, 100_000.0, "buy") == pytest.approx(0.01)
    assert price_impact(1000.0, 100_000.0, "sell") == pytest.approx(1000.0 / 101_000.0)
    assert price_impact(1000.0, 0.0) == 0.0


def test_replay_all_sorts_and_dedupes_delays():
    results = replay_all(
        [buy(1000, 2.0)],
        make_series([(1000, 2.0)]),
        make_liq(),
        [15, 0, 5, 5],
        ReplayConfig(),
    )
    assert [result.delay for result in results] == [0, 5, 15]


def _point(delay: int, usd: float) -> SimpleNamespace:
    return SimpleNamespace(delay=delay, total_usd=usd)


def test_alpha_half_life_interpolates_between_delays():
    # 100 at 0s, 60 at 5s, 40 at 10s -> half (50) is crossed at 7.5s
    half_life = alpha_half_life([_point(0, 100), _point(5, 60), _point(10, 40)])
    assert half_life == pytest.approx(7.5)


def test_robust_half_life_requires_the_drop_to_hold():
    from app.engine import alpha_half_life_robust

    # dip at 5s recovers at 10s -> not confirmed
    assert alpha_half_life_robust([_point(0, 100), _point(5, 40), _point(10, 80)]) is None
    # drop holds -> interpolated between 0 and 5
    assert alpha_half_life_robust(
        [_point(0, 100), _point(5, 40), _point(10, 30)]
    ) == pytest.approx(4.1667, abs=1e-3)
    # crossing at 10, confirmed at 20
    assert alpha_half_life_robust(
        [_point(0, 100), _point(5, 60), _point(10, 40), _point(20, 45)]
    ) == pytest.approx(7.5)


def test_half_life_bracket_covers_the_last_point():
    from app.engine import alpha_half_life_bracket, alpha_half_life_robust

    # only the last plotted delay is below half: report the bracket, not ">"
    bracket = alpha_half_life_bracket(
        [_point(0, 100), _point(60, 80), _point(120, 40), _point(300, 30)]
    )
    assert bracket == pytest.approx({"low": 60.0, "high": 120.0, "exact": 105.0})
    # the crossing at the final delay has no following point to confirm it
    assert alpha_half_life_robust(
        [_point(0, 100), _point(60, 80), _point(120, 40)]
    ) is None
    assert alpha_half_life_bracket(
        [_point(0, 100), _point(60, 80), _point(120, 40)]
    ) == pytest.approx({"low": 60.0, "high": 120.0, "exact": 105.0})


def test_half_life_bracket_with_two_points():
    from app.engine import alpha_half_life_bracket

    assert alpha_half_life_bracket([_point(0, 100), _point(30, 40)]) == pytest.approx(
        {"low": 0.0, "high": 30.0, "exact": 25.0}
    )


def test_half_life_bracket_ignores_a_one_point_dip():
    from app.engine import alpha_half_life_bracket

    # 5s dips below half but recovers at 10s; 20s confirms
    bracket = alpha_half_life_bracket(
        [_point(0, 100), _point(5, 40), _point(10, 80), _point(20, 40)]
    )
    assert bracket == pytest.approx({"low": 10.0, "high": 20.0, "exact": 17.5})


def test_half_life_bracket_edge_cases():
    from app.engine import alpha_half_life_bracket

    assert alpha_half_life_bracket([_point(0, -10), _point(5, -20)]) is None
    assert alpha_half_life_bracket([_point(0, 100)]) is None
    assert alpha_half_life_bracket([_point(5, 100), _point(10, 40)]) is None
    # exactly half counts as a crossing, and the bracket is a point risk-free
    assert alpha_half_life_bracket(
        [_point(0, 100), _point(5, 50), _point(10, 30)]
    ) == pytest.approx({"low": 0.0, "high": 5.0, "exact": 5.0})


def test_alpha_half_life_edge_cases():
    assert alpha_half_life([_point(0, -10), _point(5, -20)]) is None
    assert alpha_half_life([_point(0, 100), _point(5, 80)]) is None
    assert alpha_half_life([_point(1, 100)]) is None
    assert alpha_half_life([_point(0, 100), _point(5, 50)]) == pytest.approx(5.0)
