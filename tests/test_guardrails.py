from app.guardrails import compute_guardrails


def result(curve, *, reserve=100_000, impact=None, fidelity=0.5):
    rows = []
    for delay, value in curve.items():
        fill = {
            "delay": delay,
            "size_usd": 100.0,
            "side": "buy",
            "reserve_usd": reserve,
        }
        if impact is not None:
            fill["reserve_usd"] = 0.0
            fill["impact"] = impact
        rows.append(
            {
                "delay": delay,
                "total_pct": value,
                "fills": [fill] if delay == 30 else [],
            }
        )
    return {
        "wallet": "Test",
        "analyzed_at": "2026-12-13T10:00:00+00:00",
        "results": rows,
        "fidelity": {"median_error_pct": fidelity},
        "trades": {"analyzed": 10},
        "common": {"trades": 10},
    }


def test_fast_decay_gets_a_short_delay_cap_and_small_slippage():
    guards = compute_guardrails(
        result({0: 14.2, 10: -13.7, 30: -36.2, 60: 17.3, 300: None, 600: None})
    )
    assert guards["max_delay_s"] == 3
    assert guards["max_slippage_bps"] == 10
    assert guards["max_trade_size_usd"] == 1000
    assert guards["liquidity"]["fills_with_reserve"] == 1
    assert guards["copy_allowed"] is False
    assert guards["max_extra_cost_pct"] == 0
    assert guards["breakeven_s"] == 5.1


def test_surviving_wallet_gets_the_full_tested_horizon():
    guards = compute_guardrails(result({0: 8.0, 10: 7.8, 30: 7.6, 60: 7.5, 300: 7.4, 600: 7.3}))
    assert guards["max_delay_s"] == 600
    assert guards["max_slippage_bps"] == 200
    assert guards["copy_allowed"] is True
    assert guards["max_extra_cost_pct"] == 7.1
    assert guards["breakeven_s"] == 600.0


def test_negative_at_zero_gets_zero_delay():
    guards = compute_guardrails(result({0: -1.2, 30: -1.1}))
    assert guards["max_delay_s"] == 0
    assert guards["breakeven_s"] == 0.0


def test_liquidity_can_be_derived_from_the_fill_impact():
    guards = compute_guardrails(result({0: 2.0, 30: 1.0}, impact=0.005))
    assert guards["liquidity"]["reserves_derived"] == 1
    assert guards["liquidity"]["median_reserve_usd"] == 20000
    assert guards["max_trade_size_usd"] == 200


def test_missing_liquidity_reports_none():
    guards = compute_guardrails(result({0: 2.0, 30: 1.0}, reserve=0))
    assert guards["max_trade_size_usd"] is None
    assert guards["liquidity"]["fills_with_reserve"] == 0
