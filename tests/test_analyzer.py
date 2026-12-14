"""Analyzer tests: parsing, budget reporting and request counting."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app.analyzer import (
    AnalyzeOptions,
    _largest_fitting_suffix,
    analyze_wallet,
    verdict_for,
)
from app.cg_client import CoinGeckoClient, RawResponse
from app.config import Settings
from app.demo import DemoError, DemoStore
from app.engine import Trade

NOW = 1_796_000_000
TS = NOW - 3600
POOL = "poolA"
WALLET = "AbCdEfGhJkMnPqRsTuVwXyZaBcDeFgHjKmNpQrStUvWx"
TOKEN = "TokenMint1111111111111111111111111111111111"
SOL = "So11111111111111111111111111111111111111112"


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, params):
        self.calls.append({"url": url, "params": dict(params)})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def ok(payload: dict) -> RawResponse:
    return RawResponse(200, {}, json.dumps(payload))


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def trade_attributes(ts: int, side: str, price: float) -> dict:
    if side == "buy":
        from_token, to_token = SOL, TOKEN
        from_amount, to_amount = "500", "500"
        price_from, price_to = "1.0", str(price)
    else:
        from_token, to_token = TOKEN, SOL
        from_amount, to_amount = "500", "1000"
        price_from, price_to = str(price), "1.0"
    return {
        "pool_address": POOL,
        "block_timestamp": iso(ts),
        "tx_hash": f"tx{ts}{side}",
        "kind": side,
        "from_token_address": from_token,
        "to_token_address": to_token,
        "from_token_amount": from_amount,
        "to_token_amount": to_amount,
        "price_from_in_usd": price_from,
        "price_to_in_usd": price_to,
        "volume_in_usd": "1000",
        "is_anomalous": False,
    }


def wallet_payload(trades: list[dict]) -> dict:
    return {
        "data": [{"id": "x", "type": "trade", "attributes": item} for item in trades],
        "meta": {"next_cursor": None},
    }


def pool_payload() -> dict:
    return {
        "data": {
            "id": f"solana_{POOL}",
            "type": "pool",
            "attributes": {
                "address": POOL,
                "name": "TEST / SOL",
                "reserve_in_usd": "100000",
                "base_token_liquidity_usd": "50000",
                "quote_token_liquidity_usd": "50000",
            },
            "relationships": {
                "base_token": {"data": {"id": f"solana_{TOKEN}", "type": "token"}},
                "quote_token": {"data": {"id": f"solana_{SOL}", "type": "token"}},
            },
        },
        "included": [
            {"id": f"solana_{TOKEN}", "type": "token", "attributes": {"symbol": "TEST"}},
            {"id": f"solana_{SOL}", "type": "token", "attributes": {"symbol": "SOL"}},
        ],
    }


def ohlcv_payload() -> dict:
    return {
        "data": {
            "attributes": {
                "ohlcv_list": [
                    [TS, 2.0, 2.0, 2.0, 2.0, 0],
                    [TS + 5, 1.9, 1.9, 1.9, 1.9, 0],
                ]
            }
        }
    }


def test_analyze_wallet_parses_and_counts(tmp_path):
    transport = FakeTransport(
        [
            ok(wallet_payload([trade_attributes(TS, "buy", 2.0), trade_attributes(TS + 5, "sell", 1.9)])),
            ok(pool_payload()),
            ok(ohlcv_payload()),
        ]
    )
    settings = Settings(api_key="test-key", cache_dir=tmp_path / "cache", min_interval=0.0)
    client = CoinGeckoClient(settings, transport=transport, sleeper=lambda _: None)

    analysis = analyze_wallet(
        client,
        WALLET,
        AnalyzeOptions(delays=(0, 5)),
        now_ts=NOW,
    )

    assert analysis.trades_fetched == 2
    assert analysis.trades_analyzed == 2
    assert analysis.dropped_trade_cap == 0
    assert analysis.pools_analyzed == 1
    assert [result.delay for result in analysis.results] == [0, 5]
    assert analysis.api["api_requests"] == 3
    assert analysis.fidelity["samples"] == 2
    # simulated fill (fee + impact) vs the wallet's actual fill is no longer ~0
    assert analysis.fidelity["median_error_pct"] > 0.5
    assert analysis.common_trades == 2
    assert analysis.common_delays == (0, 5)
    assert len(analysis.results_full) == 2

    zero = analysis.results[0]
    assert zero.trades_priced == 2
    assert zero.carried == 0
    assert zero.fills[0].symbol == "TEST"
    assert zero.fills[1].market_price == 1.9
    # wallet bought 500 and sold 500 tokens, so the copier closes its whole lot
    assert zero.fills[1].tokens == pytest.approx(zero.fills[0].tokens, abs=1e-6)
    assert zero.fills[1].flags == []
    assert zero.fills[1].realized_usd < 0

    payload = analysis.to_dict()
    json.dumps(payload)  # must be serializable for the API and samples
    assert payload["trades"]["analyzed"] == 2
    assert payload["trades"]["first_ts"] == TS
    assert payload["trades"]["last_ts"] == TS + 5


def test_marking_age_and_net_exit_fields(tmp_path):
    transport = FakeTransport(
        [
            ok(wallet_payload([trade_attributes(TS, "buy", 2.0)])),
            ok(pool_payload()),
            ok(ohlcv_payload()),
            ok(ohlcv_payload()),  # latest mark for the open lot
        ]
    )
    settings = Settings(api_key="test-key", cache_dir=tmp_path / "cache", min_interval=0.0)
    client = CoinGeckoClient(settings, transport=transport, sleeper=lambda _: None)

    analysis = analyze_wallet(
        client,
        WALLET,
        AnalyzeOptions(delays=(0,)),
        now_ts=NOW,
    )
    payload = analysis.to_dict()
    bucketed = NOW - NOW % 60
    assert payload["marking"]["as_of"] == bucketed
    assert payload["marking"]["ages"][POOL] == bucketed - TS
    zero = payload["results"][0]
    assert zero["unrealized_net_usd"] < zero["unrealized_usd"]
    assert zero["total_net_usd"] == pytest.approx(
        zero["realized_usd"] + zero["unrealized_net_usd"]
    )
    assert zero["stale_marks"] == 1
    assert zero["illiquid_exits"] == 0


def test_max_trades_is_reported_not_hidden(tmp_path):
    transport = FakeTransport(
        [
            ok(wallet_payload([trade_attributes(TS, "buy", 2.0), trade_attributes(TS + 5, "sell", 1.9)])),
            ok(pool_payload()),
            ok(ohlcv_payload()),
        ]
    )
    settings = Settings(api_key="test-key", cache_dir=tmp_path / "cache", min_interval=0.0)
    client = CoinGeckoClient(settings, transport=transport, sleeper=lambda _: None)

    analysis = analyze_wallet(
        client,
        WALLET,
        AnalyzeOptions(delays=(0,), max_trades=1),
        now_ts=NOW,
    )

    assert analysis.trades_fetched == 2
    assert analysis.trades_analyzed == 1
    assert analysis.dropped_trade_cap == 1
    assert any("MAX_TRADES" in warning for warning in analysis.warnings)


def sol_base_pool_payload() -> dict:
    return {
        "data": {
            "id": f"solana_{POOL}",
            "type": "pool",
            "attributes": {
                "address": POOL,
                "name": "SOL / TEST",
                "reserve_in_usd": "100000",
                "base_token_liquidity_usd": "50000",
                "quote_token_liquidity_usd": "50000",
            },
            "relationships": {
                "base_token": {"data": {"id": f"solana_{SOL}", "type": "token"}},
                "quote_token": {"data": {"id": f"solana_{TOKEN}", "type": "token"}},
            },
        },
        "included": [
            {"id": f"solana_{SOL}", "type": "token", "attributes": {"symbol": "SOL"}},
            {"id": f"solana_{TOKEN}", "type": "token", "attributes": {"symbol": "TEST"}},
        ],
    }


def test_quote_base_pools_are_skipped(tmp_path):
    # base token is wSOL: candles would price the SOL leg, not the traded token
    transport = FakeTransport(
        [
            ok(wallet_payload([trade_attributes(TS, "buy", 2.0)])),
            ok(sol_base_pool_payload()),
        ]
    )
    settings = Settings(api_key="test-key", cache_dir=tmp_path / "cache", min_interval=0.0)
    client = CoinGeckoClient(settings, transport=transport, sleeper=lambda _: None)

    analysis = analyze_wallet(
        client,
        WALLET,
        AnalyzeOptions(delays=(0,), max_candle_chunks=10),
        now_ts=NOW,
    )

    assert analysis.trades_analyzed == 0
    assert analysis.dropped_quote_base == 1
    assert analysis.dropped_chunk_cap == 0
    assert any("quote asset" in warning for warning in analysis.warnings)
    assert analysis.to_dict()["trades"]["dropped_quote_base"] == 1


def test_largest_fitting_suffix_drops_oldest_trades():
    trades = [
        Trade(ts=1000, pool="p", token="t", side="buy", price_usd=1.0),
        Trade(ts=5000, pool="p", token="t", side="buy", price_usd=1.0),
    ]
    assert _largest_fitting_suffix(trades, 0, 2) == 0
    assert _largest_fitting_suffix(trades, 0, 1) == 1


def _verdict_row(delay, pct):
    return {"delay": delay, "total_pct": pct}


def test_verdict_is_plain_and_covers_the_main_cases():
    missing = verdict_for([_verdict_row(0, 10.0)])
    assert missing["tone"] == "muted"
    assert "Not enough priced" in missing["text"]

    within = verdict_for(
        [_verdict_row(0, 0.81), _verdict_row(30, -1.98)], fidelity_pct=0.80
    )
    assert within["tone"] == "warn"
    assert "No measurable edge at 0s" in within["text"]

    turns = verdict_for([_verdict_row(0, 10.0), _verdict_row(30, -2.0)])
    assert turns["tone"] == "bad"
    assert turns["text"] == "Copying this wallet 30s late turns its edge negative."

    negative = verdict_for([_verdict_row(0, -1.0), _verdict_row(30, -2.0)])
    assert negative["tone"] == "bad"
    assert "even at 0s" in negative["text"]

    half = verdict_for([_verdict_row(0, 10.0), _verdict_row(30, 4.0)])
    assert half["tone"] == "warn"
    assert "loses half its edge or more" in half["text"]

    part = verdict_for([_verdict_row(0, 10.0), _verdict_row(30, 8.0)])
    assert part["tone"] == "warn"
    assert "loses part of its edge" in part["text"]

    intact = verdict_for([_verdict_row(0, 10.0), _verdict_row(30, 9.5)])
    assert intact["tone"] == "good"
    assert "most of its edge intact" in intact["text"]


def test_verdict_accepts_objects_and_unusual_order():
    class Row:
        def __init__(self, delay, pct):
            self.delay = delay
            self.total_pct = pct

    unusual = verdict_for([Row(0, -1.0), Row(30, 2.0)])
    assert unusual["tone"] == "warn"
    assert "Unprofitable at 0s" in unusual["text"]


def test_options_reject_non_finite_size_and_fee():
    with pytest.raises(ValueError):
        AnalyzeOptions(size_usd=float("nan"))
    with pytest.raises(ValueError):
        AnalyzeOptions(size_usd=float("inf"))
    with pytest.raises(ValueError):
        AnalyzeOptions(fee=float("nan"))
    with pytest.raises(ValueError):
        AnalyzeOptions(fee=float("inf"))


def test_demo_store_loads_and_rejects_bad_files(tmp_path):
    sample = {
        "wallet": WALLET,
        "label": "Sample",
        "analyzed_at": "2026-12-09T10:00:00+00:00",
        "analysis": {"wallet": WALLET},
    }
    (tmp_path / f"{WALLET}.json").write_text(json.dumps(sample), encoding="utf-8")
    (tmp_path / "index.json").write_text(
        json.dumps({"samples": [{"wallet": WALLET, "file": f"{WALLET}.json"}]}),
        encoding="utf-8",
    )

    store = DemoStore(tmp_path)
    loaded = store.load(WALLET)
    assert loaded is not None
    assert loaded["analysis"]["wallet"] == WALLET
    assert store.default()["wallet"] == WALLET

    with pytest.raises(DemoError):
        store._read("../index.json")

    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    (bad_dir / "index.json").write_text(
        json.dumps({"samples": [{"wallet": "W", "file": "missing.json"}]}),
        encoding="utf-8",
    )
    with pytest.raises(DemoError):
        DemoStore(bad_dir).load("W")
