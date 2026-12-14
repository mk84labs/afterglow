"""Bot-signal heuristics and the trending wallet scan."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.cg_client import ApiResult
from app.trending import WalletEvent, detect_bot, trending_wallets

BASE = 1_796_000_000


def event(ts, *, side="buy", token="A", pool="p1", block="1", wallet="w") -> WalletEvent:
    return WalletEvent(wallet=wallet, ts=ts, block=block, pool=pool, token=token, side=side, usd=0.0)


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_high_frequency_is_flagged():
    events = [event(BASE + index * 60, token=f"T{index}") for index in range(30)]
    # all 30 trades fall inside one rolling hour -> 30/hour
    signals = detect_bot(events)
    assert signals["is_bot_like"] is True
    assert signals["trades_per_hour"] == pytest.approx(30.0)
    assert [reason["code"] for reason in signals["reasons"]] == ["high_frequency"]


def test_high_frequency_boundary_is_twenty_one_trades():
    twenty = [event(BASE + index * 180, token=f"T{index}") for index in range(20)]
    assert detect_bot(twenty)["trades_per_hour"] == pytest.approx(20.0)
    assert detect_bot(twenty)["is_bot_like"] is False

    twenty_one = [event(BASE + index * 180, token=f"T{index}") for index in range(21)]
    assert detect_bot(twenty_one)["trades_per_hour"] == pytest.approx(21.0)
    assert detect_bot(twenty_one)["is_bot_like"] is True


def test_round_trip_boundary_is_ten_seconds():
    assert detect_bot([event(1000), event(1010, side="sell")])[
        "round_trips_under_10s"
    ] == 1
    eleven = detect_bot([event(1000), event(1011, side="sell")])
    assert eleven["round_trips_under_10s"] == 0
    assert eleven["is_bot_like"] is False


def test_round_trip_under_ten_seconds_is_flagged():
    signals = detect_bot([event(1000), event(1005, side="sell")])
    assert signals["is_bot_like"] is True
    assert signals["round_trips_under_10s"] == 1
    assert signals["reasons"][0]["code"] == "round_trip_under_10s"


def test_multi_pool_same_block_must_repeat():
    # one block with two pools is usually a single aggregator-routed swap
    single = detect_bot(
        [event(1000, block="77", pool="p1"), event(1010, block="77", pool="p2")]
    )
    assert single["is_bot_like"] is False
    assert single["max_pools_in_one_block"] == 2
    assert single["multi_pool_blocks"] == 1

    few = detect_bot(
        [
            event(1000 + index * 100, block=str(70 + index), pool=pool)
            for index in range(4)
            for pool in ("p1", "p2")
        ]
    )
    assert few["is_bot_like"] is False
    assert few["multi_pool_blocks"] == 4

    repeated = detect_bot(
        [
            event(1000 + index * 100, block=str(70 + index), pool=pool)
            for index in range(5)
            for pool in ("p1", "p2")
        ]
    )
    assert repeated["is_bot_like"] is True
    assert repeated["multi_pool_blocks"] == 5
    assert [reason["code"] for reason in repeated["reasons"]] == ["multi_pool_same_block"]


def test_quiet_wallet_is_not_flagged():
    events = [
        event(BASE, token="A", block="1"),
        event(BASE + 86400, token="B", block="2"),
        event(BASE + 2 * 86400, token="C", block="3"),
    ]
    signals = detect_bot(events)
    assert signals["is_bot_like"] is False
    assert signals["reasons"] == []


class FakeClient:
    settings = SimpleNamespace(network="solana")

    def __init__(self, trades):
        self._trades = trades

    def trending_pools(self):
        return ApiResult([{"attributes": {"address": "pool1", "name": "TEST / SOL"}}])

    def pool_trades(self, pool_address, start_ts, end_ts, **kwargs):
        return ApiResult(self._trades)

    def stats(self):
        return {"api_requests": 0, "cache_hits": 0, "rate_limited": 0, "stale_served": 0}

    def stats_delta(self, before):
        return {"api_requests": 0, "cache_hits": 0, "rate_limited": 0, "stale_served": 0}


def size_trade(ts, wallet, volume=1000.0, block=1, side="buy", token="TOKEN"):
    return {
        "pool_address": "pool1",
        "block_timestamp": iso(ts),
        "block_number": block,
        "tx_from_address": wallet,
        "kind": side,
        "from_token_address": "SOL" if side == "buy" else token,
        "to_token_address": token if side == "buy" else "SOL",
        "volume_in_usd": str(volume),
    }


def test_trending_scan_flags_bots_but_keeps_them():
    bot_trades = [size_trade(BASE + index * 20, "bot-wallet") for index in range(30)]
    human_trades = [size_trade(BASE, "human-wallet", volume=50.0, block=99)]
    client = FakeClient(bot_trades + human_trades)

    result = trending_wallets(client, limit=5, pools=1, now_ts=BASE + 3600)

    wallets = {row["wallet"]: row for row in result["wallets"]}
    assert wallets["bot-wallet"]["is_bot_like"] is True
    assert wallets["bot-wallet"]["reasons"][0]["code"] == "high_frequency"
    assert wallets["human-wallet"]["is_bot_like"] is False
    assert wallets["human-wallet"]["reasons"] == []
    assert result["thresholds"]["trades_per_hour_gt"] == 20.0
    assert result["thresholds"]["round_trip_seconds"] == 10
