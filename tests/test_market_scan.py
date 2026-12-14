import json
from dataclasses import dataclass

import app.market_scan as market_scan
from app.market_scan import MarketScanStore, aggregate, discover_candidates, row_from_analysis

WALLET_A = "4PBowBcee7qdMv2xvK3LpWsvSdRvF5VRxo7mmTMPnmvR"
WALLET_B = "24sooxvh6thrZjNu86YX6AqzpS1jRRa5QyF336yBRizi"
WALLET_C = "2k2jJVet1SeAKvVSbvd8pZbqpaLcbMgRmYx8EhNTUJf9"
WALLET_D = "CAcPyBM3t7NhrFDAVxToqoBoM8zumrXf8NPsj7Pn9pa9"


@dataclass
class Result:
    data: object


class FakeClient:
    def trending_pools(self):
        return Result(
            [
                {
                    "attributes": {"address": "pool1", "name": "AAA / SOL"},
                    "relationships": {
                        "base_token": {"data": {"id": f"solana_token1"}}
                    },
                }
            ]
        )

    def top_traders(self, token, *, traders=20):
        return Result(
            [
                {
                    "address": WALLET_A,
                    "label": "",
                    "realized_pnl_usd": "1000",
                    "total_buy_count": 4,
                    "total_sell_count": 4,
                },
                {
                    "address": WALLET_B,
                    "label": "Binance",
                    "realized_pnl_usd": "900",
                },
            ]
        )

    def pool_trades(self, *args, **kwargs):
        return Result([])

    def stats(self):
        return {"api_requests": 0}

    def stats_delta(self, before):
        return {"api_requests": 1}


def test_discovery_ranks_real_traders_and_skips_exchanges():
    found = discover_candidates(FakeClient(), limit=10)
    assert [row["wallet"] for row in found["candidates"]] == [WALLET_A]
    assert found["candidates"][0]["token"] == "AAA / SOL"


class RoundRobinClient(FakeClient):
    def trending_pools(self):
        return Result(
            [
                {
                    "attributes": {"address": "poolA", "name": "AAA / SOL"},
                    "relationships": {"base_token": {"data": {"id": "solana_mintA"}}},
                },
                {
                    "attributes": {"address": "poolB", "name": "BBB / SOL"},
                    "relationships": {"base_token": {"data": {"id": "solana_mintB"}}},
                },
            ]
        )

    def top_traders(self, token, *, traders=20):
        wallets = (
            [WALLET_A, WALLET_C, "3utYZ7Aqqqe5S2ohuGZsWefQKdPqqkHHzZnqJkPJUgvK"]
            if token == "mintA"
            else [WALLET_B, WALLET_D, "4GQeEya6ZTwvXre4Br6ZfDyfe2WQMkcDz2QbkJZazVqS"]
        )
        return Result(
            [
                {
                    "address": wallet,
                    "label": "",
                    "realized_pnl_usd": str(1000 - index),
                }
                for index, wallet in enumerate(wallets)
            ]
        )

    def new_pools(self, *, page=1):
        return Result([])


def test_candidates_are_taken_round_robin_across_pools():
    found = discover_candidates(
        RoundRobinClient(), pools=2, per_pool=2, limit=4
    )
    assert [row["wallet"] for row in found["candidates"]] == [
        WALLET_A,
        WALLET_B,
        WALLET_C,
        WALLET_D,
    ]
    assert [row["token"] for row in found["candidates"]] == [
        "AAA / SOL",
        "BBB / SOL",
        "AAA / SOL",
        "BBB / SOL",
    ]
    assert len(found["pools_scanned"]) == 2


def test_curated_wallets_can_be_excluded_from_discovery():
    found = discover_candidates(
        RoundRobinClient(),
        pools=2,
        per_pool=2,
        limit=4,
        exclude={WALLET_A, WALLET_C},
    )
    wallets = [row["wallet"] for row in found["candidates"]]
    assert WALLET_A not in wallets
    assert WALLET_C not in wallets
    assert WALLET_B in wallets
    assert WALLET_D in wallets


class FakeAnalysis:
    def to_dict(self):
        return {
            "wallet": WALLET_A,
            "analyzed_at": "2026-12-13T10:00:00+00:00",
            "results": [
                {"delay": 0, "total_pct": 10.0, "coverage_pct": 100},
                {"delay": 10, "total_pct": -2.0, "coverage_pct": 100},
                {"delay": 30, "total_pct": -5.0, "coverage_pct": 100},
            ],
            "fidelity": {"median_error_pct": 0.5},
            "trades": {"analyzed": 20},
            "common": {"trades": 18},
            "bot": {"is_bot_like": False},
            "outlier": {"share": 0.75},
        }

    @property
    def trades_analyzed(self):
        return 20


def test_row_and_aggregate():
    row = row_from_analysis({"wallet": WALLET_A, "label": "", "pnl_usd": 10}, FakeAnalysis())
    assert row["return_0s_pct"] == 10.0
    assert row["return_30s_pct"] == -5.0
    assert row["coverage_pct"] == 90.0
    assert row["stamp"] == "UNCOPYABLE"
    assert row["outlier_share"] == 0.75
    assert [point["delay"] for point in row["curve"]] == [0, 10, 30]

    agg = aggregate([row])
    assert agg["total"] == 1
    assert agg["unprofitable_30s"] == 1
    assert "1 of 1" in agg["headline"]


def test_store_builds_and_caches_without_network(tmp_path, monkeypatch):
    monkeypatch.setattr(market_scan, "analyze_wallet", lambda *args, **kwargs: FakeAnalysis())

    @dataclass
    class Settings:
        network: str = "solana"
        market_scan_wallets: int = 10

    store = MarketScanStore(tmp_path / "scan.json")
    scan = store.build(Settings(), FakeClient(), limit=1)
    assert scan["ready"] is True
    assert scan["wallets"][0]["wallet"] == WALLET_A
    assert scan["aggregate"]["total"] == 1
    assert scan["wallets"][0]["stamp"] == "UNCOPYABLE"

    store._write(scan)
    reloaded = MarketScanStore(tmp_path / "scan.json")
    assert reloaded.get()["wallets"][0]["wallet"] == WALLET_A
    assert json.loads((tmp_path / "scan.json").read_text(encoding="utf-8"))["ready"] is True


def test_a_rate_limited_build_is_marked_incomplete(tmp_path, monkeypatch):
    from app.cg_client import CGRateLimited

    def boom(*args, **kwargs):
        raise CGRateLimited("rate limited")

    monkeypatch.setattr(market_scan, "analyze_wallet", boom)

    @dataclass
    class Settings:
        network: str = "solana"
        market_scan_wallets: int = 10

    store = MarketScanStore(tmp_path / "scan.json")
    scan = store.build(Settings(), FakeClient(), limit=1)
    assert scan["complete"] is False
    assert scan["warnings"]


def test_partial_build_keeps_the_previous_cache(tmp_path, monkeypatch):
    old = {
        "ready": True,
        "complete": True,
        "updated_at": "2026-12-13T10:00:00+00:00",
        "wallets": [{"wallet": WALLET_A, "return_30s_pct": -1.0}],
        "aggregate": {"total": 1},
    }
    path = tmp_path / "scan.json"
    path.write_text(json.dumps(old), encoding="utf-8")

    @dataclass
    class Settings:
        network: str = "solana"
        market_scan_wallets: int = 10

    store = MarketScanStore(path)
    partial = {
        "ready": True,
        "complete": False,
        "updated_at": "2026-12-14T10:00:00+00:00",
        "wallets": [{"wallet": WALLET_A, "return_30s_pct": 99.0}],
        "warnings": ["top_traders AAA: request failed"],
    }
    monkeypatch.setattr(store, "build", lambda *args, **kwargs: partial)
    store._run(Settings(), lambda: object(), None)

    assert store.get()["wallets"][0]["return_30s_pct"] == -1.0
    assert json.loads(path.read_text(encoding="utf-8"))["wallets"][0]["return_30s_pct"] == -1.0
    assert store.progress["stage"] == "partial"
    assert store.progress["warning"]
    assert "partial" not in (store.progress.get("error") or "")
