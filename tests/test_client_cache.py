"""Client behaviour tests: retries, throttling, cache reuse, stale fallback."""

from __future__ import annotations

import json

import pytest

from app.cg_client import CGError, CGPlanError, CGRateLimited, CoinGeckoClient, RawResponse
from app.config import Settings

NOW = 1_796_000_000.0  # fixed clock so window clamping is deterministic


def ok(payload: dict) -> RawResponse:
    return RawResponse(200, {}, json.dumps(payload))


def err(status: int, message: str = "boom", headers: dict | None = None) -> RawResponse:
    return RawResponse(status, headers or {}, json.dumps({"status": {"error_message": message}}))


TRENDING = {"data": [{"id": "solana_pool", "attributes": {"name": "TEST / SOL"}}]}


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, params):
        self.calls.append({"url": url, "headers": dict(headers), "params": dict(params)})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make_client(tmp_path, transport, *, clock=None, max_retries=2, min_interval=0.0):
    settings = Settings(
        api_key="test-key",
        cache_dir=tmp_path / "cache",
        min_interval=min_interval,
        max_retries=max_retries,
    )
    sleeps: list[float] = []
    client = CoinGeckoClient(
        settings,
        transport=transport,
        sleeper=sleeps.append,
        clock=clock or (lambda: NOW),
    )
    return client, sleeps


def test_retries_after_rate_limit_and_honours_backoff(tmp_path):
    transport = FakeTransport([RawResponse(429, {"Retry-After": "0"}, "{}"), ok(TRENDING)])
    client, sleeps = make_client(tmp_path, transport)

    result = client.trending_pools()

    assert result.data[0]["attributes"]["name"] == "TEST / SOL"
    assert len(transport.calls) == 2
    assert len(sleeps) == 1


def test_rate_limit_exhausted_raises(tmp_path):
    transport = FakeTransport([RawResponse(429, {}, "{}"), RawResponse(429, {}, "{}")])
    client, _ = make_client(tmp_path, transport, max_retries=1)

    with pytest.raises(CGRateLimited):
        client.trending_pools()

    assert len(transport.calls) == 2


def test_second_call_is_served_from_cache(tmp_path):
    transport = FakeTransport([ok(TRENDING)])
    client, _ = make_client(tmp_path, transport)

    first = client.trending_pools()
    second = client.trending_pools()

    assert first.cached is False
    assert second.cached is True
    assert len(transport.calls) == 1


def test_stale_cache_is_served_when_api_is_down(tmp_path):
    clock = lambda: NOW  # noqa: E731
    transport = FakeTransport([ok(TRENDING)])
    client, _ = make_client(tmp_path, transport, clock=clock, max_retries=0)

    assert client.trending_pools().stale is False

    later = lambda: NOW + 3600  # noqa: E731
    client._clock = later
    transport.responses.append(err(503))
    result = client.trending_pools()

    assert result.stale is True
    assert result.cached is True
    assert result.data[0]["attributes"]["name"] == "TEST / SOL"


def test_client_error_is_not_retried(tmp_path):
    transport = FakeTransport([err(400, "Invalid wallet address")])
    client, _ = make_client(tmp_path, transport)

    with pytest.raises(CGError) as caught:
        client.trending_pools()

    assert "Invalid wallet address" in str(caught.value)
    assert caught.value.retryable is False
    assert len(transport.calls) == 1


def test_future_end_timestamp_is_clamped(tmp_path):
    transport = FakeTransport([ok({"data": [], "meta": {"next_cursor": None}})])
    client, _ = make_client(tmp_path, transport)

    client.wallet_trades_page("wallet", int(NOW) - 3600, int(NOW) + 3600)

    assert transport.calls[0]["params"]["to"] == int(NOW)


def test_window_longer_than_30_days_is_rejected(tmp_path):
    transport = FakeTransport([])
    client, _ = make_client(tmp_path, transport)

    with pytest.raises(ValueError):
        client.wallet_trades_page("wallet", int(NOW) - 31 * 86400, int(NOW))

    assert transport.calls == []


def test_ohlcv_rejects_invalid_aggregate(tmp_path):
    transport = FakeTransport([])
    client, _ = make_client(tmp_path, transport)

    with pytest.raises(ValueError):
        client.ohlcv("pool", timeframe="second", aggregate=5)


def test_plan_error_is_clear_and_not_retried(tmp_path):
    transport = FakeTransport([err(403, "endpoint not included")])
    client, _ = make_client(tmp_path, transport)

    with pytest.raises(CGPlanError) as caught:
        client.wallet_trades_page("wallet", int(NOW) - 3600, int(NOW))

    message = str(caught.value)
    assert caught.value.plan_required is True
    assert "Analyst" in message
    assert "endpoint not included" in message
    assert "test-key" not in message
    assert len(transport.calls) == 1


def test_invalid_cursor_restarts_pool_pagination_once(tmp_path):
    first = {
        "data": [{"attributes": {"kind": "buy", "tx_hash": "a"}}],
        "meta": {"next_cursor": "bad"},
    }
    fresh = {
        "data": [{"attributes": {"kind": "sell", "tx_hash": "b"}}],
        "meta": {"next_cursor": None},
    }
    transport = FakeTransport(
        [
            ok(first),
            err(400, "Invalid cursor. Restart pagination without the cursor param."),
            ok(fresh),
        ]
    )
    client, _ = make_client(tmp_path, transport)

    result = client.pool_trades("pool", int(NOW) - 3600, int(NOW), max_pages=3)

    assert [row["kind"] for row in result.data] == ["sell"]
    assert result.notes["complete"] is True
    assert transport.calls[2]["params"].get("cursor") is None
    assert len(transport.calls) == 3


def test_invalid_cursor_restarts_wallet_pagination_once(tmp_path):
    first = {
        "data": [{"attributes": {"kind": "buy", "tx_hash": "a"}}],
        "meta": {"next_cursor": "bad"},
    }
    fresh = {"data": [], "meta": {"next_cursor": None}}
    transport = FakeTransport(
        [
            ok(first),
            err(400, "Invalid cursor. Restart pagination without the cursor param."),
            ok(fresh),
        ]
    )
    client, _ = make_client(tmp_path, transport)

    result = client.wallet_trades("wallet", int(NOW) - 3600, int(NOW), max_pages=3)

    assert result.data == []
    assert transport.calls[2]["params"].get("cursor") is None


def test_top_traders_unwraps_rows(tmp_path):
    payload = {
        "data": {
            "attributes": {
                "traders": [
                    {"address": "wallet-1", "realized_pnl_usd": "123.5"},
                ]
            }
        }
    }
    transport = FakeTransport([ok(payload)])
    client, _ = make_client(tmp_path, transport)

    result = client.top_traders("mint-address", traders=15)

    assert result.data[0]["address"] == "wallet-1"
    assert transport.calls[0]["params"]["traders"] == 15
    assert transport.calls[0]["params"]["sort"] == "realized_pnl_usd_desc"
    assert "top_traders" in transport.calls[0]["url"]


def test_counters_report_api_requests_and_cache_hits(tmp_path):
    transport = FakeTransport([ok(TRENDING)])
    client, _ = make_client(tmp_path, transport)

    before = client.stats()
    client.trending_pools()
    client.trending_pools()
    delta = client.stats_delta(before)

    assert delta["api_requests"] == 1
    assert delta["cache_hits"] == 1


def test_api_key_is_only_sent_in_a_header(tmp_path):
    transport = FakeTransport([ok(TRENDING)])
    client, _ = make_client(tmp_path, transport)

    client.trending_pools()

    call = transport.calls[0]
    assert call["headers"]["x-cg-pro-api-key"] == "test-key"
    assert "test-key" not in call["url"]
