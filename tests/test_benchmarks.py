import json

from app.benchmarks import BenchmarkCache, _iso, _options_for, summarize
from app.config import Settings
from app.demo import DemoStore

WALLET_A = "4PBowBcee7qdMv2xvK3LpWsvSdRvF5VRxo7mmTMPnmvR"
WALLET_B = "24sooxvh6thrZjNu86YX6AqzpS1jRRa5QyF336yBRizi"
WALLET_C = "2k2jJVet1SeAKvVSbvd8pZbqpaLcbMgRmYx8EhNTUJf9"


def payload(wallet, label, kind, p0, p30, fidelity=0.5, coverage=10):
    return {
        "wallet": wallet,
        "label": label,
        "kind": kind,
        "analyzed_at": "2026-12-13T10:00:00+00:00",
        "analysis": {
            "wallet": wallet,
            "results": [
                {"delay": 0, "total_pct": p0},
                {"delay": 30, "total_pct": p30},
            ],
            "fidelity": {"median_error_pct": fidelity},
            "trades": {"analyzed": coverage},
            "common": {"trades": coverage},
            "bot": {"is_bot_like": False},
        },
    }


def write_sample(root, item):
    (root / f"{item['wallet']}.json").write_text(json.dumps(item), encoding="utf-8")


def test_summarize_uses_the_analysis_not_the_index(tmp_path):
    item = payload(WALLET_A, "Hero", "sniper", 14.2, -36.2)
    item["return_30s_pct"] = 99.0  # stale index summary must be ignored
    summary = summarize(item)
    assert summary["return_0s_pct"] == 14.2
    assert summary["return_30s_pct"] == -36.2
    assert summary["stamp"] == "UNCOPYABLE"
    assert summary["coverage_pct"] == 100.0


def test_roles_pick_a_decaying_hero_and_a_survivor(tmp_path):
    samples = tmp_path / "samples"
    samples.mkdir()
    items = [
        payload(WALLET_A, "Hero sniper", "sniper", 14.2, -36.2),
        payload(WALLET_B, "Smart #2", "smart", 8.0, 7.6, fidelity=0.48),
        payload(WALLET_C, "Sniper ref", "sniper", 0.8, -2.0, fidelity=0.8),
    ]
    for item in items:
        write_sample(samples, item)
    (samples / "index.json").write_text(
        json.dumps(
            {
                "samples": [
                    {"wallet": item["wallet"], "label": item["label"], "kind": item["kind"]}
                    for item in items
                ]
            }
        ),
        encoding="utf-8",
    )
    cache = BenchmarkCache(DemoStore(samples), tmp_path / "benchmarks")
    summaries = cache.summaries()
    assert summaries[0]["wallet"] == WALLET_A
    assert summaries[0]["role"] == "hero"
    assert summaries[1]["wallet"] == WALLET_B
    assert summaries[1]["role"] == "survivor"
    assert summaries[2]["role"] == "other"


def test_refresh_keeps_the_sample_scope():
    entry = {
        "analysis": {
            "params": {
                "token_filter": "Mint111",
                "delays": [0, 30],
                "days": 2,
                "max_trades": 120,
                "max_pools": 12,
                "max_candle_chunks": 260,
            }
        }
    }
    options = _options_for(entry, Settings(api_key=""))
    assert options.token_filter == "Mint111"
    assert options.delays == (0, 30)
    assert options.days == 2
    assert options.max_trades == 120
    assert options.max_pools == 12


def test_refresh_is_ignored_when_it_changes_the_conclusion(tmp_path):
    samples = tmp_path / "samples"
    benchmarks = tmp_path / "benchmarks"
    samples.mkdir()
    benchmarks.mkdir()
    item = payload(WALLET_B, "Smart #2", "smart", 8.0, 7.6, fidelity=0.48)
    write_sample(samples, item)
    (samples / "index.json").write_text(
        json.dumps({"samples": [{"wallet": WALLET_B, "label": item["label"]}]}),
        encoding="utf-8",
    )
    drifted = payload(WALLET_B, "Smart #2", "smart", 0.9, -1.9, fidelity=0.48)
    drifted["source"] = "live"
    drifted["cached_at"] = "2026-12-14T10:00:00+00:00"
    write_sample(benchmarks, drifted)

    cache = BenchmarkCache(DemoStore(samples), benchmarks)
    summary = cache.summaries()[0]
    assert summary["source"] == "sample"
    assert summary["return_30s_pct"] == 7.6
    assert cache.get(WALLET_B)["source"] == "sample"


def test_refresh_is_used_when_it_reproduces_the_sample(tmp_path):
    samples = tmp_path / "samples"
    benchmarks = tmp_path / "benchmarks"
    samples.mkdir()
    benchmarks.mkdir()
    item = payload(WALLET_B, "Smart #2", "smart", 8.0, 7.6, fidelity=0.48)
    write_sample(samples, item)
    (samples / "index.json").write_text(
        json.dumps({"samples": [{"wallet": WALLET_B, "label": item["label"]}]}),
        encoding="utf-8",
    )
    same = payload(WALLET_B, "Smart #2", "smart", 8.1, 7.5, fidelity=0.48)
    same["source"] = "live"
    same["cached_at"] = "2026-12-14T10:00:00+00:00"
    write_sample(benchmarks, same)

    cache = BenchmarkCache(DemoStore(samples), benchmarks)
    assert cache.summaries()[0]["source"] == "live"
    assert cache.get(WALLET_B)["cached_at"] == "2026-12-14T10:00:00+00:00"


def test_refresh_is_skipped_within_the_ttl(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    samples.mkdir()
    item = payload(WALLET_B, "Smart #2", "smart", 8.0, 7.6)
    write_sample(samples, item)
    (samples / "index.json").write_text(
        json.dumps({"samples": [{"wallet": WALLET_B, "label": item["label"]}]}),
        encoding="utf-8",
    )
    now = 1_800_000_000.0
    cache = BenchmarkCache(
        DemoStore(samples), tmp_path / "benchmarks", ttl_s=3600, clock=lambda: now
    )
    cache._mark_refresh(_iso(now))
    now += 960  # 16 minutes later, still inside the 1h TTL

    def boom():
        raise AssertionError("the client must not be created")

    report = cache.refresh(Settings(api_key=""), boom)
    assert report["reason"] == "recent"


def test_default_entry_is_the_hero(tmp_path):
    samples = tmp_path / "samples"
    samples.mkdir()
    items = [
        payload(WALLET_A, "Hero sniper", "sniper", 14.2, -36.2),
        payload(WALLET_B, "Smart #2", "smart", 8.0, 7.6),
    ]
    for item in items:
        write_sample(samples, item)
    (samples / "index.json").write_text(
        json.dumps({"samples": [{"wallet": item["wallet"], "label": item["label"]} for item in items]}),
        encoding="utf-8",
    )
    cache = BenchmarkCache(DemoStore(samples), tmp_path / "benchmarks")
    assert cache.default()["wallet"] == WALLET_A
