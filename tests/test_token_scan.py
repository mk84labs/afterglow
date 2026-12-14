import time
from dataclasses import dataclass

import app.token_scan as token_scan
from app.cache import JsonCache
from app.cg_client import CGRateLimited
from app.config import Settings
from app.token_scan import TokenScanStore, build_token_scan

WALLET_WIN = "4PBowBcee7qdMv2xvK3LpWsvSdRvF5VRxo7mmTMPnmvR"
WALLET_LOSE = "24sooxvh6thrZjNu86YX6AqzpS1jRRa5QyF336yBRizi"
WALLET_EXCHANGE = "2k2jJVet1SeAKvVSbvd8pZbqpaLcbMgRmYx8EhNTUJf9"
WALLET_CURATED = "CAcPyBM3t7NhrFDAVxToqoBoM8zumrXf8NPsj7Pn9pa9"
MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"


@dataclass
class Result:
    data: object


class FakeClient:
    def pool_trades(self, *args, **kwargs):
        return Result(
            [
                {"kind": "buy", "tx_from_address": WALLET_WIN, "volume_in_usd": "1000"},
                {"kind": "buy", "tx_from_address": WALLET_LOSE, "volume_in_usd": "900"},
                {"kind": "buy", "tx_from_address": WALLET_EXCHANGE, "volume_in_usd": "2000"},
                {"kind": "buy", "tx_from_address": WALLET_CURATED, "volume_in_usd": "800"},
                {"kind": "sell", "tx_from_address": WALLET_WIN, "volume_in_usd": "400"},
            ]
        )

    def top_traders(self, token, *, traders=50):
        return Result(
            [
                {"address": WALLET_EXCHANGE, "label": "Binance"},
                {"address": WALLET_WIN, "label": ""},
            ]
        )

    def stats(self):
        return {"api_requests": 0}

    def stats_delta(self, before):
        return {"api_requests": 3}


class FakeAnalysis:
    def __init__(self, wallet, p0, p30, p5):
        self.wallet = wallet
        self.p0 = p0
        self.p30 = p30
        self.p5 = p5

    @property
    def trades_analyzed(self):
        return 4

    def to_dict(self):
        return {
            "wallet": self.wallet,
            "network": "solana",
            "source": "coingecko",
            "analyzed_at": "2026-12-13T10:00:00+00:00",
            "window": {"days": 7},
            "params": {"delays": [0, 5, 10, 30, 60, 300, 600], "size_usd": 1000},
            "trades": {"analyzed": 4},
            "common": {"trades": 4},
            "results": [
                {"delay": delay, "total_pct": value, "coverage_pct": 100, "fills": []}
                for delay, value in (
                    (0, self.p0),
                    (5, self.p5),
                    (10, self.p30),
                    (30, self.p30),
                    (60, self.p30),
                    (300, self.p30),
                    (600, self.p30),
                )
            ],
            "fidelity": {"median_error_pct": 0.5},
            "bot": {"is_bot_like": False},
            "pools_analyzed": 1,
            "warnings": [],
        }


def fake_search(query):
    return {
        "query": query,
        "symbol": "BONK",
        "name": "Bonk",
        "mint": MINT,
        "pool": "pool1",
        "pool_name": "Bonk / SOL",
        "liquidity_usd": 180_000.0,
        "volume_24h_usd": 58_000.0,
        "price_usd": 0.0000018,
    }


def test_token_scan_builds_rows_and_an_honest_verdict(monkeypatch, tmp_path):
    def fake_analyze(client, wallet, options):
        if wallet == WALLET_WIN:
            return FakeAnalysis(wallet, 5.0, 3.0, 4.0)
        return FakeAnalysis(wallet, -1.0, -3.0, -2.0)

    monkeypatch.setattr(token_scan, "analyze_wallet", fake_analyze)
    settings = Settings(
        api_key="test",
        demo_mode=False,
        live_enabled=True,
        cache_dir=tmp_path / "cache",
    )
    scan = build_token_scan(
        settings,
        FakeClient(),
        "BONK",
        exclude={WALLET_CURATED},
        search=fake_search,
    )
    assert scan["ready"] is True
    assert scan["complete"] is True
    assert scan["token"]["symbol"] == "BONK"
    assert scan["token"]["liquidity_usd"] == 180_000
    assert scan["verdict"]["scanned"] == 2
    assert scan["verdict"]["judged"] == 2
    assert scan["verdict"]["survive_5s"] == 1
    assert "1 of 2 active traders on $BONK survive a 5s copy delay" in scan["verdict"]["label"]
    wallets = [row["wallet"] for row in scan["traders"]]
    assert WALLET_EXCHANGE not in wallets
    assert WALLET_CURATED not in wallets
    winner = scan["traders"][0]
    assert winner["wallet"] == WALLET_WIN
    assert winner["stamp"] == "COPYABLE"
    assert winner["archetype"] == "Conviction Swing"
    assert winner["net_5s"] == 4.0
    assert winner["analysis"]["archetype_key"] == "CONVICTION_SWING"
    assert winner["analysis"]["results"][1]["delay"] == 5


def test_token_scan_store_caches_and_expires(monkeypatch, tmp_path):
    payload = {
        "ready": True,
        "source": "live",
        "query": "BONK",
        "updated_at": "2026-12-13T10:00:00+00:00",
        "token": {"symbol": "BONK"},
        "verdict": {"label": "1 of 1"},
        "traders": [],
    }
    monkeypatch.setattr(token_scan, "build_token_scan", lambda *args, **kwargs: payload)
    now = [1_800_000_000.0]
    store = TokenScanStore(
        JsonCache(tmp_path / "cache"), ttl_s=60, clock=lambda: now[0]
    )
    settings = Settings(api_key="test", demo_mode=False, cache_dir=tmp_path / "cache")
    assert store.start(settings, lambda: FakeClient(), "BONK") == "started"
    for _ in range(100):
        if store.get("BONK") is not None:
            break
        time.sleep(0.02)
    assert store.get("BONK")["token"]["symbol"] == "BONK"
    assert store.start(settings, lambda: FakeClient(), "BONK") == "cached"
    now[0] += 61
    assert store.get("BONK") is None


def test_scan_is_cached_under_the_resolved_mint(monkeypatch, tmp_path):
    payload = {
        "ready": True,
        "source": "live",
        "query": "BONK",
        "updated_at": "2026-12-13T10:00:00+00:00",
        "token": {"symbol": "BONK", "name": "Bonk", "mint": MINT},
        "traders": [{"wallet": WALLET_WIN, "net_30s": 1.0}],
    }
    monkeypatch.setattr(token_scan, "build_token_scan", lambda *args, **kwargs: payload)
    cache = JsonCache(tmp_path / "cache")
    store = TokenScanStore(cache)
    settings = Settings(api_key="test", demo_mode=False, cache_dir=tmp_path / "cache")
    assert store.start(settings, lambda: FakeClient(), "BONK") == "started"
    for _ in range(100):
        if store.get("BONK") is not None:
            break
        time.sleep(0.02)
    assert store.get("BONK")["token"]["mint"] == MINT
    assert store.get(MINT)["token"]["symbol"] == "BONK"
    assert cache.get("token_scan", TokenScanStore._mint_key(MINT)) is not None
    assert cache.get("token_scan", TokenScanStore._key("BONK")) is None


def test_find_wallet_uses_the_index_and_ignores_expired_rows(tmp_path):
    cache = JsonCache(tmp_path / "cache")
    payload = {
        "ready": True,
        "source": "live",
        "query": "BONK",
        "token": {"symbol": "BONK", "mint": MINT},
        "traders": [{"wallet": WALLET_WIN, "net_0s": 1.0}],
    }
    cache.put("token_scan", "abc123", payload, 60, now=1000)
    now = [1000.0]
    store = TokenScanStore(cache, clock=lambda: now[0])

    assert store.find_wallet(WALLET_WIN)["net_0s"] == 1.0
    cache.clear("token_scan")
    assert store.find_wallet(WALLET_WIN)["net_0s"] == 1.0  # memory index, no rescans
    now[0] = 1061
    assert store.find_wallet(WALLET_WIN) is None


def test_legacy_query_cache_migrates_to_the_mint_key(tmp_path):
    payload = {
        "ready": True,
        "source": "live",
        "query": "BONK",
        "updated_at": "2026-12-14T09:27:27+00:00",
        "token": {"symbol": "BONK", "name": "Bonk", "mint": MINT},
        "traders": [{"wallet": WALLET_WIN, "net_30s": 1.0}],
    }
    now = 1_800_000_000.0
    cache = JsonCache(tmp_path / "cache")
    cache.put("token_scan", TokenScanStore._key("BONK"), payload, 600, now=now)
    store = TokenScanStore(cache, ttl_s=1800, clock=lambda: now)

    served = store.get("BONK")
    assert served["token"]["mint"] == MINT
    migrated = cache.get("token_scan", TokenScanStore._mint_key(MINT))
    assert migrated is not None and migrated.is_fresh(now)
    settings = Settings(api_key="test", demo_mode=False, cache_dir=tmp_path / "cache")
    calls = []
    assert store.start(settings, lambda: calls.append(1), "BONK") == "cached"
    assert calls == []


def test_rate_limit_stops_the_token_scan_and_marks_it_incomplete(monkeypatch):
    calls = []

    def rate_limited(client, wallet, options):
        calls.append(wallet)
        raise CGRateLimited("rate limited")

    monkeypatch.setattr(token_scan, "analyze_wallet", rate_limited)
    settings = Settings(
        api_key="test", demo_mode=False, live_enabled=True, cache_dir="cache"
    )
    scan = build_token_scan(
        settings,
        FakeClient(),
        "BONK",
        exclude={WALLET_CURATED},
        search=fake_search,
    )
    assert scan["complete"] is False
    assert len(calls) == 1
    assert scan["warnings"]


def test_partial_token_scan_is_not_cached(monkeypatch, tmp_path):
    partial = {
        "ready": True,
        "complete": False,
        "source": "live",
        "query": "BONK",
        "token": {"symbol": "BONK", "mint": MINT},
        "traders": [],
        "warnings": ["abcd12…: analysis failed"],
    }
    monkeypatch.setattr(token_scan, "build_token_scan", lambda *args, **kwargs: partial)
    cache = JsonCache(tmp_path / "cache")
    now = [1_800_000_000.0]
    store = TokenScanStore(cache, ttl_s=1800, clock=lambda: now[0])
    settings = Settings(api_key="test", demo_mode=False, cache_dir=tmp_path / "cache")
    assert store.start(settings, lambda: FakeClient(), "BONK") == "started"
    for _ in range(100):
        if store.progress("BONK").get("stage") != "searching":
            break
        time.sleep(0.02)
    time.sleep(0.05)
    assert store.get("BONK") is None
    assert cache.get("token_scan", TokenScanStore._mint_key(MINT)) is None
    progress = store.progress("BONK")
    assert progress["stage"] == "error"
    assert "incomplete" in progress["error"]


def test_find_wallet_reads_disk_cache(tmp_path):
    cache = JsonCache(tmp_path / "cache")
    payload = {
        "ready": True,
        "source": "live",
        "query": "BONK",
        "traders": [{"wallet": "AbCdEfGhJkMnPqRsTuVwXyZaBcDeFgHjKmNpQrStUvWx", "net_0s": 1.0}],
    }
    cache.put("token_scan", "abc123", payload, 600)
    store = TokenScanStore(cache)
    assert store.find_wallet("AbCdEfGhJkMnPqRsTuVwXyZaBcDeFgHjKmNpQrStUvWx")["net_0s"] == 1.0
    assert store.find_wallet("ZbCdEfGhJkMnPqRsTuVwXyZaBcDeFgHjKmNpQrStUvWx") is None
