"""Cached Market Scan of trending Solana traders.

Candidates come from CoinGecko's trending pools and their ``top_traders``
list (ranked by realized PnL), supplemented by the busiest senders in the last
few hours of pool trades. Each candidate is replayed once with a reduced
budget, sequentially, and the whole leaderboard is cached for a TTL so public
traffic never re-runs it.

The scan is deliberately capped: it spends real API quota, so it runs in one
background thread, one wallet at a time, and stops on plan or rate errors.
"""

from __future__ import annotations

import json
import os
import statistics
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .analyzer import AnalyzeOptions, analyze_wallet, is_solana_address, verdict_for
from .cg_client import CGError
from .scoring import archetype_fields, classify

SCAN_DELAYS = (0, 10, 30, 60, 600)
EXCHANGE_WORDS = {
    "exchange",
    "binance",
    "coinbase",
    "okx",
    "bybit",
    "kraken",
    "gate",
    "kucoin",
    "htx",
    "bitfinex",
    "upbit",
    "mexc",
    "crypto.com",
}


def _iso(ts: float | None = None) -> str:
    moment = datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc)
    return moment.isoformat(timespec="seconds")


def _age(stamp: str | None, now: float) -> float | None:
    if not stamp:
        return None
    try:
        parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return max(0.0, now - parsed.timestamp())


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _exchange_label(label: str) -> bool:
    text = (label or "").lower()
    return any(word in text for word in EXCHANGE_WORDS)


def _pool_tokens(client: Any, pools: int, warnings: list[str]) -> list[dict[str, str]]:
    """Up to ``pools`` distinct base tokens from trending, then new pools."""
    items: list[Any] = []
    try:
        items.extend(client.trending_pools().data or [])
    except CGError:
        warnings.append("trending_pools: request failed")
    if len(items) < pools:
        new_pools = getattr(client, "new_pools", None)
        if new_pools is not None:
            for page in (1, 2):
                try:
                    items.extend(new_pools(page=page).data or [])
                except CGError:
                    warnings.append(f"new_pools page {page}: request failed")
    tokens: list[dict[str, str]] = []
    seen_pools: set[str] = set()
    seen_mints: set[str] = set()
    for item in items:
        attributes = item.get("attributes") or {}
        relationships = item.get("relationships") or {}
        pool = str(attributes.get("address") or "")
        ref = ((relationships.get("base_token") or {}).get("data") or {}).get("id") or ""
        if not pool or pool in seen_pools or "_" not in ref:
            continue
        mint = ref.split("_", 1)[1]
        if mint in seen_mints:
            continue
        seen_pools.add(pool)
        seen_mints.add(mint)
        tokens.append(
            {
                "mint": mint,
                "pool": pool,
                "name": str(attributes.get("name") or ""),
            }
        )
        if len(tokens) >= pools:
            break
    return tokens


def discover_candidates(
    client: Any,
    *,
    pools: int = 12,
    traders: int = 20,
    per_pool: int = 4,
    limit: int = 32,
    exclude: set[str] | None = None,
) -> dict[str, Any]:
    """Top profitable traders per token, taken round-robin across pools.

    One dominant token can no longer fill the whole leaderboard: the first
    pass takes each pool's best wallet, the second pass each pool's next, and
    so on until ``limit`` or ``per_pool`` is reached.
    """
    warnings: list[str] = []
    tokens = _pool_tokens(client, pools, warnings)
    pools_scanned = [{"pool": token["pool"], "name": token["name"]} for token in tokens]

    per_pool_lists: list[list[dict[str, Any]]] = []
    found_wallets: set[str] = set()
    for token in tokens:
        try:
            rows = client.top_traders(token["mint"], traders=traders).data
        except CGError:
            warnings.append(
                f"top_traders {token['name'] or token['mint'][:8]}: request failed"
            )
            per_pool_lists.append([])
            continue
        ranked: list[dict[str, Any]] = []
        for row in rows or []:
            wallet = str(row.get("address") or "")
            if not is_solana_address(wallet) or (exclude and wallet in exclude):
                continue
            label = str(row.get("label") or row.get("name") or "").strip()
            if _exchange_label(label):
                continue
            pnl = _float(row.get("realized_pnl_usd"))
            if pnl <= 0:
                continue
            ranked.append(
                {
                    "wallet": wallet,
                    "label": label,
                    "pnl_usd": pnl,
                    "buy_count": int(_float(row.get("total_buy_count"))),
                    "sell_count": int(_float(row.get("total_sell_count"))),
                    "token": token["name"],
                    "pool": token["pool"],
                    "discovery": "top_traders",
                }
            )
        ranked.sort(key=lambda row: (row["pnl_usd"], row["wallet"]), reverse=True)
        ranked = ranked[:per_pool]
        found_wallets.update(row["wallet"] for row in ranked)
        per_pool_lists.append(ranked)

    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rank in range(per_pool):
        for ranked in per_pool_lists:
            if len(selected) >= limit:
                break
            if rank >= len(ranked):
                continue
            candidate = ranked[rank]
            if candidate["wallet"] in seen:
                continue
            seen.add(candidate["wallet"])
            selected.append(candidate)
        if len(selected) >= limit:
            break

    return {
        "candidates": selected,
        "pools_scanned": pools_scanned,
        "tokens": [token["mint"] for token in tokens],
        "warnings": warnings,
        "found": len(found_wallets),
    }


def row_from_analysis(
    candidate: dict[str, Any], analysis: Any
) -> dict[str, Any]:
    data = analysis.to_dict()
    results = [row for row in (data.get("results") or []) if isinstance(row, dict)]
    by_delay: dict[int, dict[str, Any]] = {}
    for row in results:
        try:
            by_delay[int(row["delay"])] = row
        except (KeyError, TypeError, ValueError):
            continue

    def pct(delay: int) -> float | None:
        value = (by_delay.get(delay) or {}).get("total_pct")
        return float(value) if value is not None else None

    fidelity = data.get("fidelity") or {}
    band = fidelity.get("median_error_pct")
    trades = data.get("trades") or {}
    common = data.get("common") or {}
    analyzed_count = int(trades.get("analyzed") or 0)
    common_count = int(common.get("trades") or 0)
    coverage = (common_count / analyzed_count * 100.0) if analyzed_count else 0.0
    p0 = pct(0)
    p30 = pct(30)
    label = candidate.get("label") or ""
    return {
        "wallet": data.get("wallet") or candidate["wallet"],
        "label": label,
        "pnl_usd": candidate.get("pnl_usd", 0.0),
        "discovery": candidate.get("discovery", "top_traders"),
        "token": candidate.get("token", ""),
        "analyzed_at": data.get("analyzed_at"),
        "trades_analyzed": analyzed_count,
        "trades_first_ts": trades.get("first_ts"),
        "trades_last_ts": trades.get("last_ts"),
        "window_days": (data.get("window") or {}).get("days"),
        "pools_analyzed": data.get("pools_analyzed"),
        "common_trades": common_count,
        "coverage_pct": round(coverage, 2),
        "fidelity_pct": band,
        "return_0s_pct": p0,
        "return_30s_pct": p30,
        "return_600s_pct": pct(600),
        "half_life_s": data.get("half_life_s"),
        "outlier_share": (data.get("outlier") or {}).get("share"),
        "bot_like": bool((data.get("bot") or {}).get("is_bot_like")),
        "verdict": data.get("verdict") or verdict_for(results, band),
        **archetype_fields(data),
        "stamp": classify(p0, p30, band, coverage),
        "curve": [
            {
                "delay": int(row["delay"]),
                "total_pct": row.get("total_pct"),
                "coverage_pct": row.get("coverage_pct"),
            }
            for row in results
            if row.get("delay") is not None
        ],
    }


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    judged = [row for row in rows if row.get("return_30s_pct") is not None]
    negative = [row for row in judged if row["return_30s_pct"] <= 0]
    positive = [row for row in judged if row["return_30s_pct"] > 0]
    copyable = [row for row in judged if row.get("stamp") == "COPYABLE"]
    values = [row["return_30s_pct"] for row in judged]
    return {
        "total": len(judged),
        "unprofitable_30s": len(negative),
        "profitable_30s": len(positive),
        "copyable": len(copyable),
        "median_30s_pct": round(statistics.median(values), 3) if values else None,
        "headline": (
            f"{len(negative)} of {len(judged)} trending Solana wallets turn "
            "unprofitable after a 30s copy delay"
            if judged
            else "No wallet could be judged in this scan."
        ),
    }


class MarketScanStore:
    def __init__(
        self,
        path: Path,
        ttl_s: float = 6 * 3600.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self.ttl_s = float(ttl_s)
        self.clock = clock
        self._lock = threading.RLock()
        self._cache: dict[str, Any] | None = self._read()
        self._thread: threading.Thread | None = None
        self._last_attempt = 0.0
        self.progress: dict[str, Any] = {
            "scanning": False,
            "done": 0,
            "total": 0,
            "stage": "idle",
            "error": None,
            "warning": None,
        }

    def _read(self) -> dict[str, Any] | None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("wallets"), list):
            return None
        payload.setdefault("ready", True)
        payload.setdefault("source", "live")
        return payload

    def get(self) -> dict[str, Any] | None:
        with self._lock:
            return self._cache

    def scanning(self) -> bool:
        with self._lock:
            thread = self._thread
            return bool(self.progress.get("scanning")) or (
                thread is not None and thread.is_alive()
            )

    def fresh(self) -> bool:
        with self._lock:
            cached = self._cache
        if not cached:
            return False
        age = _age(cached.get("updated_at"), self.clock())
        return age is not None and age < self.ttl_s

    def build(
        self,
        settings: Any,
        client: Any,
        *,
        limit: int | None = None,
        exclude: set[str] | None = None,
    ) -> dict[str, Any]:
        started = time.time()
        stats_before = client.stats()
        discovery = discover_candidates(
            client,
            pools=getattr(settings, "market_scan_pools", 12),
            per_pool=getattr(settings, "market_scan_per_pool", 4),
            limit=limit or getattr(settings, "market_scan_wallets", 32),
            exclude=exclude,
        )
        candidates = discovery["candidates"]
        total = len(candidates)
        with self._lock:
            self.progress.update(
                scanning=True, done=0, total=total, stage="analyzing", error=None
            )
        options = AnalyzeOptions(
            delays=SCAN_DELAYS,
            size_usd=1000.0,
            fee=0.003,
            days=30,
            max_trades=50,
            max_pools=5,
            max_candle_chunks=50,
            max_fetch_pages=2,
        )
        rows: list[dict[str, Any]] = []
        warnings = list(discovery["warnings"])
        for index, candidate in enumerate(candidates, start=1):
            try:
                analysis = analyze_wallet(client, candidate["wallet"], options)
            except Exception as exc:  # noqa: BLE001 - one wallet must not kill the scan
                warnings.append(f"{candidate['wallet'][:6]}…: analysis failed")
                if exc.__class__.__name__ in {"CGRateLimited", "CGPlanError"}:
                    break
                with self._lock:
                    self.progress["done"] = index
                continue
            if (analysis.trades_analyzed or 0) > 0:
                rows.append(row_from_analysis(candidate, analysis))
            with self._lock:
                self.progress["done"] = index
        rows.sort(
            key=lambda row: (
                row["return_30s_pct"] is not None,
                row["return_30s_pct"] if row["return_30s_pct"] is not None else 0.0,
            ),
            reverse=True,
        )
        complete = not warnings and bool(rows)
        scan = {
            "ready": True,
            "complete": complete,
            "source": "live",
            "network": getattr(settings, "network", "solana"),
            "updated_at": _iso(self.clock()),
            "duration_s": round(time.time() - started, 1),
            "window_days": 30,
            "delays": list(SCAN_DELAYS),
            "pools_scanned": discovery["pools_scanned"],
            "candidates_found": discovery["found"],
            "wallets": rows,
            "aggregate": aggregate(rows),
            "warnings": warnings,
            "api": client.stats_delta(stats_before),
            "cost_note": (
                "Returns are raw replay results. The dashboard subtracts the "
                "extra round-trip cost you select, client-side."
            ),
            "method": (
                "Round-robin across up to 12 trending pools; each wallet replayed "
                "on its own 30-day trades with a reduced budget (50 trades, 5 pools, "
                "50 candle chunks, delays 0/10/30/60/600)."
            ),
        }
        return scan

    def _write(self, scan: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(scan, handle, ensure_ascii=False)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def start(
        self,
        settings: Any,
        client_factory: Callable[[], Any],
        *,
        force: bool = False,
        limit: int | None = None,
        exclude: set[str] | None = None,
    ) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            if not force and self.fresh():
                return False
            now = self.clock()
            if not force and now - self._last_attempt < 60:
                return False
            self._last_attempt = now
            thread = threading.Thread(
                target=self._run,
                args=(settings, client_factory, limit, exclude),
                daemon=True,
                name="market-scan",
            )
            self._thread = thread
            thread.start()
            return True

    def _run(
        self,
        settings: Any,
        client_factory: Callable[[], Any],
        limit: int | None,
        exclude: set[str] | None = None,
    ) -> None:
        with self._lock:
            self.progress.update(
                scanning=True,
                done=0,
                total=0,
                stage="discovering",
                error=None,
                warning=None,
            )
        try:
            client = client_factory()
            scan = self.build(settings, client, limit=limit, exclude=exclude)
            complete = scan.get("complete")
            if complete is None:
                complete = not scan.get("warnings") and bool(scan.get("wallets"))
            if complete:
                self._write(scan)
                with self._lock:
                    self._cache = scan
                    self.progress.update(scanning=False, stage="done", warning=None)
            else:
                # A partial or rate-limited build must never replace a good
                # leaderboard; the caller keeps serving the old cache.
                with self._lock:
                    has_cache = self._cache is not None
                    self.progress.update(
                        scanning=False,
                        stage="partial",
                        warning=(
                            "Market Scan was incomplete; keeping the previous "
                            "cached leaderboard."
                            if has_cache
                            else "Market Scan was incomplete; no leaderboard is "
                            "available yet. Try again later."
                        ),
                    )
        except Exception as exc:  # noqa: BLE001 - background boundary
            message = "Market scan failed."
            if exc.__class__.__name__ in {"CGRateLimited", "CGPlanError"}:
                message = "Market scan was rate limited or not allowed by the plan."
            with self._lock:
                has_cache = self._cache is not None
                self.progress.update(
                    scanning=False,
                    stage="error",
                    error=message,
                    warning=(
                        f"{message} Keeping the previous cached leaderboard."
                        if has_cache
                        else message
                    ),
                )
