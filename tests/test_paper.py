import pytest

from app.paper import MAX_IMPACT, copy_impact, fill_reserve_usd


def test_direct_reserve_wins():
    value, source = fill_reserve_usd({"reserve_usd": 50_000, "size_usd": 100, "side": "buy"})
    assert value == 50_000
    assert source == "reserve"


def test_buy_reserve_is_derived_from_the_replayed_impact():
    value, source = fill_reserve_usd(
        {"size_usd": 100, "impact": 0.005, "side": "buy"}
    )
    assert value == pytest.approx(20_000)
    assert source == "derived"


def test_sell_reserve_is_derived_from_the_replayed_impact():
    value, source = fill_reserve_usd(
        {"size_usd": 100, "impact": 100 / 20_100, "side": "sell"}
    )
    assert value == pytest.approx(20_000)
    assert source == "derived"


def test_missing_impact_is_unavailable():
    value, source = fill_reserve_usd({"size_usd": 100, "side": "buy"})
    assert value == 0
    assert source == "unavailable"


def test_copy_impact_and_cap():
    assert copy_impact(100, 20_000) == pytest.approx(0.0025)
    assert copy_impact(1_000_000, 1_000) == MAX_IMPACT
    assert copy_impact(100, 0) == 0
