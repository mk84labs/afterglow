"""API tests for jobs and demo mode (no network)."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

import app.server as server
from app.analyzer import AnalyzeOptions
from app.cg_client import CGRateLimited
from app.config import ConfigError, Settings
from app.jobs import JobStore

WALLET = "AbCdEfGhJkMnPqRsTuVwXyZaBcDeFgHjKmNpQrStUvWx"
UNKNOWN = "ZbCdEfGhJkMnPqRsTuVwXyZaBcDeFgHjKmNpQrStUvWx"
ANALYZED_AT = "2026-12-09T10:00:00+00:00"


def sample_payload() -> dict:
    return {
        "wallet": WALLET,
        "label": "Demo wallet",
        "analyzed_at": ANALYZED_AT,
        "source": "coingecko",
        "analysis": {
            "wallet": WALLET,
            "network": "solana",
            "source": "coingecko",
            "analyzed_at": ANALYZED_AT,
            "params": {"delays": [0, 30, 600], "size_usd": 1000},
            "trades": {"fetched": 2, "analyzed": 2},
            "common": {"trades": 2, "total_trades": 2},
            "fidelity": {"median_error_pct": 0.25},
            "results": [
                {"delay": 0, "total_usd": 10.0, "total_pct": 1.0, "fills": []},
                {"delay": 30, "total_usd": -4.0, "total_pct": -0.4, "fills": []},
                {"delay": 600, "total_usd": -6.0, "total_pct": -0.6, "fills": []},
            ],
            "half_life_s": 5.0,
            "warnings": [],
            "api": {"api_requests": 0},
        },
    }


@pytest.fixture()
def client(tmp_path):
    samples = tmp_path / "samples"
    samples.mkdir()
    (samples / f"{WALLET}.json").write_text(json.dumps(sample_payload()), encoding="utf-8")
    (samples / "index.json").write_text(
        json.dumps(
            {
                "samples": [
                    {
                        "wallet": WALLET,
                        "label": "Demo wallet",
                        "analyzed_at": ANALYZED_AT,
                        "file": f"{WALLET}.json",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    settings = Settings(
        api_key="",
        demo_mode=True,
        samples_dir=samples,
        cache_dir=tmp_path / "cache",
    )
    server._settings = settings
    server._client = None
    server._jobs = JobStore()
    server.reset_live_guard()
    server.reset_benchmarks()
    server.reset_market_scan()
    server.reset_token_scan()
    yield TestClient(server.app)
    server._settings = None
    server._client = None
    server._jobs = JobStore()
    server.reset_live_guard()
    server.reset_benchmarks()
    server.reset_market_scan()
    server.reset_token_scan()


def test_health_and_samples(client):
    health = client.get("/api/health").json()
    assert health["ok"] is True
    assert health["demo_mode"] is True
    assert health["key_present"] is False

    listing = client.get("/api/samples").json()
    assert listing["demo_mode"] is True
    assert [item["wallet"] for item in listing["samples"]] == [WALLET]


def test_analyze_creates_a_finished_job_with_the_sample(client):
    start = client.post("/api/analyze", json={"wallet": WALLET})
    assert start.status_code == 200
    accepted = start.json()
    assert accepted["status"] == "done"
    assert accepted["reused"] is False

    job = client.get(accepted["status_url"]).json()
    assert job["status"] == "done"
    assert job["stage"] == "done"
    assert job["percent"] == 100
    assert job["result"]["demo"]["enabled"] is True
    assert job["result"]["demo"]["reason"] == "benchmark"
    assert job["result"]["demo"]["analyzed_at"] == ANALYZED_AT
    assert job["result"]["served"]["cached"] is True
    assert job["result"]["served"]["as_of"] == ANALYZED_AT
    assert job["result"]["archetype_key"] == "MEV_SNIPER"
    assert job["result"]["archetype_reason"]
    assert job["result"]["guardrails"]["copy_allowed"] is False
    assert job["result"]["demo"]["note"].startswith("Benchmark wallet served")
    assert job["result"]["results"][0]["delay"] == 0
    assert job["result"]["verdict"]["text"]
    assert job["result"]["verdict"]["tone"] in {"bad", "warn", "good", "muted"}


def test_unknown_wallet_job_reports_demo_no_sample(client):
    accepted = client.post("/api/analyze", json={"wallet": UNKNOWN}).json()
    assert accepted["status"] == "error"

    job = client.get(accepted["status_url"]).json()
    assert job["error"]["code"] == "demo_no_sample"
    assert job["error"]["samples"][0]["wallet"] == WALLET


def test_invalid_address_is_rejected_before_a_job_starts(client):
    response = client.post("/api/analyze", json={"wallet": "not-an-address"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_empty_wallet_returns_default_sample(client):
    accepted = client.post("/api/analyze", json={}).json()
    job = client.get(accepted["status_url"]).json()
    assert job["result"]["wallet"] == WALLET


def test_demo_flags_size_mismatch(client):
    accepted = client.post("/api/analyze", json={"wallet": WALLET, "size": 500}).json()
    job = client.get(accepted["status_url"]).json()
    assert job["result"]["demo"]["size_mismatch"] is True
    assert job["result"]["demo"]["stored_size_usd"] == 1000


def test_unknown_job_returns_404(client):
    response = client.get("/api/jobs/does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "job_not_found"


def test_trending_wallets_route_is_gone(client):
    assert client.get("/api/trending-wallets").status_code == 404


def test_rate_limit_falls_back_to_a_sample(client, monkeypatch):
    server._settings = replace(server._settings, demo_mode=False, api_key="test-key")

    def boom():
        raise CGRateLimited("rate limited")

    monkeypatch.setattr(server, "get_client", boom)
    job, _ = server._jobs.start(WALLET)
    server._run_job(job.id, WALLET, AnalyzeOptions(delays=(0, 5)), 1000)

    job = server._jobs.get(job.id)
    assert job.status == "done"
    assert job.result["demo"]["enabled"] is True
    assert job.result["demo"]["reason"] == "rate_limited"


def test_missing_key_falls_back_to_a_sample(client, monkeypatch):
    server._settings = replace(server._settings, demo_mode=False, api_key="")

    def boom():
        raise ConfigError("missing key")

    monkeypatch.setattr(server, "get_client", boom)
    job, _ = server._jobs.start(WALLET)
    server._run_job(job.id, WALLET, AnalyzeOptions(delays=(0, 5)), 1000)

    job = server._jobs.get(job.id)
    assert job.status == "done"
    assert job.result["demo"]["enabled"] is True
    assert job.result["demo"]["reason"] == "missing_key"


def test_normalize_delays_accepts_strings_and_lists():
    assert server.normalize_delays("5,0,5,15") == (0, 5, 15)
    assert server.normalize_delays([15, 0, 5]) == (0, 5, 15)
    assert server.normalize_delays(None) == (0, 1, 2, 5, 10, 30, 60, 120, 300, 600)
    assert server.normalize_delays("3600") == (3600,)
    with pytest.raises(ValueError):
        server.normalize_delays("0,abc")
    with pytest.raises(ValueError):
        server.normalize_delays("90000")
    with pytest.raises(ValueError):
        server.normalize_delays("3601")
    with pytest.raises(ValueError):
        server.normalize_delays(list(range(13)))


def test_rate_limiter_blocks_after_the_limit():
    now = [0.0]
    limiter = server.RateLimiter(limit=2, window_s=60.0, clock=lambda: now[0])
    assert limiter.allow("1.2.3.4") is True
    assert limiter.allow("1.2.3.4") is True
    assert limiter.allow("1.2.3.4") is False
    assert limiter.allow("5.6.7.8") is True

    now[0] = 61.0
    assert limiter.allow("1.2.3.4") is True


def test_live_disabled_rejects_analyze(client):
    server._settings = replace(
        server._settings, demo_mode=False, api_key="test-key", live_enabled=False
    )
    response = client.post("/api/analyze", json={"wallet": UNKNOWN})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "live_disabled"


def test_live_busy_returns_503_when_all_slots_are_taken(client):
    server._settings = replace(
        server._settings,
        demo_mode=False,
        api_key="test-key",
        live_enabled=True,
        live_rate_limit=100,
        live_max_concurrent=1,
    )
    server._live_slots = threading.BoundedSemaphore(1)
    assert server._live_slots.acquire(blocking=False) is True

    response = client.post("/api/analyze", json={"wallet": UNKNOWN})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "live_busy"
    server._live_slots.release()


def test_live_rate_limit_returns_429(client, monkeypatch):
    server._settings = replace(
        server._settings,
        demo_mode=False,
        api_key="test-key",
        live_enabled=True,
        live_rate_limit=1,
        live_max_concurrent=2,
    )
    monkeypatch.setattr(server, "_run_job", lambda *args, **kwargs: None)

    first = client.post("/api/analyze", json={"wallet": UNKNOWN})
    assert first.status_code == 200
    second = client.post("/api/analyze", json={"wallet": UNKNOWN})
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "rate_limited"


def test_job_timeout_marks_the_job_as_error(client, monkeypatch):
    server._settings = replace(server._settings, live_job_timeout_s=0.05)
    monkeypatch.setattr(server, "get_client", lambda: object())

    def slow(*args, **kwargs):
        time.sleep(0.2)

    monkeypatch.setattr(server, "analyze_wallet", slow)
    job, _ = server._jobs.start(WALLET)
    server._run_job(job.id, WALLET, AnalyzeOptions(delays=(0,)), 1000)

    finished = server._jobs.get(job.id)
    assert finished.status == "error"
    assert finished.error["code"] == "timeout"


def test_samples_summary_is_canonical(client):
    item = client.get("/api/samples").json()["samples"][0]
    assert item["return_0s_pct"] == 1.0
    assert item["return_30s_pct"] == -0.4
    assert item["return_600s_pct"] == -0.6
    assert item["coverage_pct"] == 100.0
    assert item["stamp"] == "UNCOPYABLE"
    assert item["role"] in {"hero", "survivor", "other"}
    assert [point["delay"] for point in item["curve"]] == [0, 30, 600]


def test_sample_endpoint_matches_the_ladder(client):
    summary = client.get("/api/samples").json()["samples"][0]
    payload = client.get(f"/api/samples/{WALLET}").json()
    row = next(row for row in payload["results"] if row["delay"] == 30)
    assert row["total_pct"] == summary["return_30s_pct"]
    assert payload["served"]["cached"] is True


def test_benchmark_reads_bypass_live_guards(client):
    server._settings = replace(
        server._settings,
        demo_mode=False,
        api_key="test-key",
        live_enabled=True,
        live_rate_limit=1,
        live_max_concurrent=1,
    )
    for _ in range(2):
        response = client.post("/api/analyze", json={"wallet": WALLET})
        assert response.status_code == 200
        job = client.get(response.json()["status_url"]).json()
        assert job["result"]["served"]["cached"] is True


def test_token_suggest_dedupes_by_mint_and_caches(client, monkeypatch):
    import app.token_scan as token_scan

    payload = {
        "data": [
            {
                "attributes": {"name": "POPCAT / SOL", "address": "POOLA", "reserve_in_usd": 1000, "volume_usd": {"h24": 10}},
                "relationships": {"base_token": {"data": {"id": "solana_MINT_POP"}}},
            },
            {
                "attributes": {"name": "POPCAT / USDC", "address": "POOLB", "reserve_in_usd": 5000, "volume_usd": {"h24": 50}},
                "relationships": {"base_token": {"data": {"id": "solana_MINT_POP"}}},
            },
            {
                "attributes": {"name": "Poppy / SOL", "address": "POOLC", "reserve_in_usd": 300, "volume_usd": {"h24": 3}},
                "relationships": {"base_token": {"data": {"id": "solana_MINT_POPPY"}}},
            },
        ],
        "included": [
            {"type": "token", "id": "solana_MINT_POP", "attributes": {"name": "Popcat", "symbol": "POPCAT"}},
            {"type": "token", "id": "solana_MINT_POPPY", "attributes": {"name": "Justice For Poppy", "symbol": "Poppy"}},
        ],
    }
    calls = []

    def fake_get_json(path, params=None, **kwargs):
        calls.append((path, params))
        return payload

    monkeypatch.setattr(token_scan, "_get_json", fake_get_json)
    server.reset_token_suggest()

    body = client.get("/api/token-suggest?q=pop").json()
    assert [row["symbol"] for row in body["tokens"]] == ["POPCAT", "Poppy"]
    assert body["tokens"][0]["name"] == "Popcat"
    assert body["tokens"][0]["mint"] == "MINT_POP"
    assert body["tokens"][0]["pool_address"] == "POOLB"
    assert len(calls) == 1

    again = client.get("/api/token-suggest?q=pop").json()
    assert again["tokens"] == body["tokens"]
    assert len(calls) == 1
    assert client.get("/api/token-suggest?q=p").json()["tokens"] == []


def test_cached_wallet_resolves_a_scan_row_and_restamps_it(client):
    scan = {
        "ready": True,
        "source": "live",
        "updated_at": ANALYZED_AT,
        "window_days": 30,
        "wallets": [
            {
                "wallet": UNKNOWN,
                "return_0s_pct": None,
                "return_30s_pct": None,
                "fidelity_pct": 0.2,
                "coverage_pct": 100.0,
                "stamp": "MARGINAL",
                "trades_analyzed": 3,
                "common_trades": 0,
                "curve": [{"delay": 0, "total_pct": None}],
            }
        ],
    }
    path = server.get_settings().cache_dir.parent / "market_scan.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(scan), encoding="utf-8")
    server.reset_market_scan()

    body = client.get(f"/api/cached-wallet/{UNKNOWN}").json()
    assert body["source"] == "market_scan"
    assert body["row"]["stamp"] == "UNRATED"
    assert body["row"]["window_days"] == 30
    assert client.get(f"/api/cached-wallet/{WALLET}").status_code == 404


def test_market_scan_falls_back_to_benchmarks(client):
    body = client.get("/api/market-scan").json()
    assert body["source"] == "benchmarks"
    assert body["aggregate"]["total"] == 1
    assert body["wallets"][0]["stamp"] == "UNCOPYABLE"


def test_cached_scan_rows_for_curated_wallets_are_filtered():
    scan = {
        "ready": True,
        "wallets": [
            {"wallet": WALLET, "return_30s_pct": -1.0},
            {"wallet": UNKNOWN, "return_30s_pct": 2.0},
        ],
    }
    filtered = server._filter_curated_wallets(scan, {WALLET})
    assert [row["wallet"] for row in filtered["wallets"]] == [UNKNOWN]
    assert filtered["aggregate"]["total"] == 1
    assert filtered["aggregate"]["unprofitable_30s"] == 0


def test_unknown_sample_returns_404(client):
    response = client.get(f"/api/samples/{UNKNOWN}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "sample_not_found"


def test_token_scan_cached_payload_is_served_without_a_live_client(client):
    from app.cache import JsonCache
    from app.token_scan import TokenScanStore

    payload = {
        "ready": True,
        "source": "live",
        "query": "BONK",
        "updated_at": ANALYZED_AT,
        "token": {"symbol": "BONK"},
        "verdict": {"label": "1 of 1 active traders on $BONK survive a 5s copy delay"},
        "traders": [],
    }
    JsonCache(server._settings.cache_dir).put(
        "token_scan", TokenScanStore._key("BONK"), payload, 1800
    )
    server.reset_token_scan()
    body = client.get("/api/token-scan?q=BONK").json()
    assert body["ready"] is True
    assert body["token"]["symbol"] == "BONK"
    assert body["served"]["cached"] is True


def test_token_suggest_is_rate_limited_per_ip(client, monkeypatch):
    monkeypatch.setattr(server, "_suggest_limiter", server.RateLimiter(limit=1, window_s=60))
    assert client.get("/api/token-suggest?q=").status_code == 200
    limited = client.get("/api/token-suggest?q=")
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"


def test_cached_wallet_is_rate_limited_per_ip(client, monkeypatch):
    monkeypatch.setattr(
        server, "_cached_wallet_limiter", server.RateLimiter(limit=1, window_s=60)
    )
    assert client.get(f"/api/cached-wallet/{WALLET}").status_code == 404
    limited = client.get(f"/api/cached-wallet/{WALLET}")
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"


def test_market_scan_refresh_has_a_global_cooldown(client, monkeypatch):
    server._settings = replace(
        server._settings, demo_mode=False, api_key="test-key", live_enabled=True
    )

    class FakeStore:
        def __init__(self):
            self.forced = 0
            self.progress = {"scanning": False, "stage": "idle"}

        def scanning(self):
            return False

        def start(self, *args, force=False, **kwargs):
            if force:
                self.forced += 1
            return True

        def get(self):
            return None

        def fresh(self):
            return False

    fake = FakeStore()
    monkeypatch.setattr(server, "get_market_scan", lambda: fake)
    monkeypatch.setattr(server, "_scan_limiter", server.RateLimiter(limit=10, window_s=600))
    server._market_refresh_last = None

    assert client.get("/api/market-scan?refresh=1").status_code == 200
    assert fake.forced == 1
    limited = client.get("/api/market-scan?refresh=1")
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert fake.forced == 1


def test_market_scan_refresh_does_not_spend_a_token_while_scanning(client, monkeypatch):
    server._settings = replace(
        server._settings, demo_mode=False, api_key="test-key", live_enabled=True
    )

    class FakeStore:
        def __init__(self):
            self.is_scanning = True
            self.forced = 0
            self.progress = {"scanning": True, "stage": "analyzing"}

        def scanning(self):
            return self.is_scanning

        def start(self, *args, force=False, **kwargs):
            if force:
                self.forced += 1
            return True

        def get(self):
            return None

        def fresh(self):
            return False

    fake = FakeStore()
    monkeypatch.setattr(server, "get_market_scan", lambda: fake)
    monkeypatch.setattr(server, "_scan_limiter", server.RateLimiter(limit=1, window_s=600))
    server._market_refresh_last = None

    for _ in range(3):
        assert client.get("/api/market-scan?refresh=1").status_code == 200
    assert fake.forced == 0

    fake.is_scanning = False
    assert client.get("/api/market-scan?refresh=1").status_code == 200
    assert fake.forced == 1


def test_unparseable_token_scan_timestamp_counts_as_fresh(client):
    from app.cache import JsonCache
    from app.token_scan import TokenScanStore

    payload = {
        "ready": True,
        "source": "live",
        "query": "BONK",
        "updated_at": "not-a-timestamp",
        "token": {"symbol": "BONK"},
        "verdict": {"label": "1 of 1"},
        "traders": [],
    }
    JsonCache(server._settings.cache_dir).put(
        "token_scan", TokenScanStore._key("BONK"), payload, 1800
    )
    server.reset_token_scan()
    body = client.get("/api/token-scan?q=BONK&refresh=1").json()
    assert body["ready"] is True
    assert body["served"]["note"] == "Refreshed recently"


def test_token_scan_rejects_an_empty_query(client):
    response = client.get("/api/token-scan?q=")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_client_cannot_raise_server_caps():
    settings = Settings(api_key="", demo_mode=True, max_trades=300)

    capped = server.options_from_request(
        server.AnalyzeRequest(wallet=WALLET, max_trades=100_000), settings
    )
    assert capped.max_trades == 300

    lowered = server.options_from_request(
        server.AnalyzeRequest(wallet=WALLET, max_trades=50), settings
    )
    assert lowered.max_trades == 50

    with pytest.raises(ValueError):
        server.options_from_request(
            server.AnalyzeRequest(wallet=WALLET, size=2_000_000), settings
        )
    with pytest.raises(ValueError):
        server.options_from_request(
            server.AnalyzeRequest(wallet=WALLET, max_trades=0), settings
        )
