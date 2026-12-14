"""Benchmark wallets: instant payloads, canonical summaries, background refresh.

The bundled samples are the first screen. They are loaded into memory at
startup so a benchmark tab costs a dictionary lookup, never a live analysis.
When a CoinGecko key is present a background thread refreshes each benchmark
into ``data/benchmarks/`` and the fresher result wins; the bundled sample stays
untouched and remains the fallback.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .analyzer import AnalyzeOptions, analyze_wallet, verdict_for
from .demo import DemoError, DemoStore
from .scoring import archetype_fields, classify

DELAYS = (0, 1, 2, 5, 10, 30, 60, 120, 300, 600)


def _iso(ts: float | None = None) -> str:
    moment = datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc)
    return moment.isoformat(timespec="seconds")


def _age_seconds(stamp: str | None, now: float) -> float | None:
    if not stamp:
        return None
    try:
        parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return max(0.0, now - parsed.timestamp())


def _consistent_live(live: dict[str, Any], base: dict[str, Any]) -> bool:
    """Accept a refreshed file only when it still measures the same wallet.

    A rolling 30-day window can change a benchmark's conclusion by tens of
    points. The bundled sample is the curated snapshot; a live refresh may
    update its timestamp only when the 0s/30s results stay close and the
    analysis scope (token filter, window) is unchanged.
    """
    live_analysis = live.get("analysis") or {}
    base_analysis = base.get("analysis") or {}
    live_results = live_analysis.get("results") or []
    base_results = base_analysis.get("results") or []
    for delay in (0, 30):
        live_value = _pct(live_results, delay)
        base_value = _pct(base_results, delay)
        if live_value is None or base_value is None:
            return False
        if abs(live_value - base_value) > 0.5:
            return False
    live_params = live_analysis.get("params") or {}
    base_params = base_analysis.get("params") or {}
    if live_params.get("token_filter") != base_params.get("token_filter"):
        return False
    return int(live_params.get("days", 30)) == int(base_params.get("days", 30))


def _pct(results: list[dict[str, Any]], delay: int) -> float | None:
    for row in results:
        try:
            current = int(row.get("delay"))
        except (TypeError, ValueError):
            continue
        if current == delay:
            value = row.get("total_pct")
            return float(value) if value is not None else None
    return None


def _kind(label: str, stored: str | None) -> str:
    if stored:
        return stored
    text = (label or "").lower()
    if text.startswith("bot"):
        return "bot"
    if text.startswith("sniper"):
        return "sniper"
    return "smart"


def summarize(payload: dict[str, Any]) -> dict[str, Any]:
    """Compact, canonical numbers computed from the analysis itself.

    The ladder and the dashboard both read this, so the frozen index summary
    can never drift from what a click actually shows.
    """
    analysis = payload.get("analysis") or {}
    results = [row for row in (analysis.get("results") or []) if isinstance(row, dict)]
    fidelity = analysis.get("fidelity") or {}
    band = fidelity.get("median_error_pct")
    trades = analysis.get("trades") or {}
    common = analysis.get("common") or {}
    analyzed = int(trades.get("analyzed") or 0)
    common_trades = int(common.get("trades") or 0)
    coverage = (common_trades / analyzed * 100.0) if analyzed else 0.0
    p0 = _pct(results, 0)
    p30 = _pct(results, 30)
    verdict = analysis.get("verdict") or verdict_for(results, band)
    label = payload.get("label") or ""
    return {
        "wallet": payload.get("wallet") or analysis.get("wallet") or "",
        "label": label,
        "kind": _kind(label, payload.get("kind")),
        "analyzed_at": payload.get("analyzed_at") or analysis.get("analyzed_at"),
        "cached_at": payload.get("cached_at") or payload.get("analyzed_at"),
        "source": payload.get("source") or "sample",
        "trades_analyzed": analyzed,
        "common_trades": common_trades,
        "coverage_pct": round(coverage, 2),
        "fidelity_pct": band,
        "half_life_s": analysis.get("half_life_s"),
        "outlier_share": (analysis.get("outlier") or {}).get("share"),
        "bot_like": bool((analysis.get("bot") or {}).get("is_bot_like")),
        "return_0s_pct": p0,
        "return_30s_pct": p30,
        "return_600s_pct": _pct(results, 600),
        "verdict": verdict,
        **archetype_fields(analysis),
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


def _options_for(entry: dict[str, Any], settings: Any) -> AnalyzeOptions:
    """Reuse the sample's own scope so a refresh cannot change what it measures."""
    params = (entry.get("analysis") or {}).get("params") or {}
    if not params:
        return AnalyzeOptions.from_settings(settings)
    try:
        return AnalyzeOptions(
            delays=tuple(int(delay) for delay in params.get("delays") or DELAYS),
            size_usd=float(params.get("size_usd", 1000.0)),
            fee=float(params.get("fee", 0.003)),
            days=int(params.get("days", 30)),
            max_trades=int(params.get("max_trades", settings.max_trades)),
            max_pools=int(params.get("max_pools", settings.max_pools)),
            max_candle_chunks=int(
                params.get("max_candle_chunks", settings.max_candle_chunks)
            ),
            max_fetch_pages=int(
                params.get("max_fetch_pages", settings.max_fetch_pages)
            ),
            lookahead_s=int(params.get("lookahead_s", 60)),
            max_size_fraction=float(params.get("max_size_fraction", 0.01)),
            max_impact=float(params.get("max_impact", 0.005)),
            token_filter=params.get("token_filter") or None,
        )
    except (TypeError, ValueError):
        return AnalyzeOptions.from_settings(settings)


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class BenchmarkCache:
    def __init__(
        self,
        samples: DemoStore,
        root: Path,
        ttl_s: float = 6 * 3600.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.samples = samples
        self.root = Path(root)
        self.ttl_s = float(ttl_s)
        self.clock = clock
        self._entries: dict[str, dict[str, Any]] | None = None
        self._summaries: list[dict[str, Any]] | None = None
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._thread_lock = threading.Lock()
        self.status: dict[str, Any] = {
            "refreshing": False,
            "last_refresh": None,
            "last_error": None,
        }

    # ------------------------------------------------------------- reading

    def _read_live(self, wallet: str) -> dict[str, Any] | None:
        path = self.root / f"{wallet}.json"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("analysis"), dict):
            return None
        payload.setdefault("source", "live")
        payload.setdefault("cached_at", payload.get("analyzed_at"))
        return payload

    def _load_entries(self, *, force: bool = False) -> dict[str, dict[str, Any]]:
        with self._lock:
            if self._entries is not None and not force:
                return self._entries
            entries: dict[str, dict[str, Any]] = {}
            try:
                index = self.samples.list_samples()
            except DemoError:
                index = []
            for item in index:
                wallet = item["wallet"]
                try:
                    bundled = self.samples.read(item.get("file") or f"{wallet}.json")
                except DemoError:
                    continue
                bundled = {
                    **bundled,
                    "source": "sample",
                    "cached_at": bundled.get("analyzed_at"),
                }
                fresh = self._read_live(wallet)
                if fresh is not None and _consistent_live(fresh, bundled):
                    payload = dict(fresh)
                else:
                    payload = bundled
                payload.setdefault("label", item.get("label") or "")
                payload.setdefault("kind", item.get("kind") or "")
                entries[wallet] = payload
            self._entries = entries
            self._summaries = None
            return entries

    def load(self) -> None:
        self._load_entries()

    def get(self, wallet: str) -> dict[str, Any] | None:
        return self._load_entries().get((wallet or "").strip())

    def wallets(self) -> set[str]:
        return set(self._load_entries().keys())

    def default(self) -> dict[str, Any] | None:
        entries = self._load_entries()
        if not entries:
            return None
        summaries = self.summaries()
        if summaries:
            return entries.get(summaries[0]["wallet"])
        return next(iter(entries.values()))

    def fresh(self, entry: dict[str, Any], now: float | None = None) -> bool:
        age = _age_seconds(entry.get("cached_at"), now if now is not None else self.clock())
        return age is not None and age < self.ttl_s

    def summaries(self) -> list[dict[str, Any]]:
        with self._lock:
            if self._summaries is not None:
                return self._summaries
            entries = self._load_entries()
            items = [summarize(entry) for entry in entries.values()]
            self._mark_roles(items)
            self._summaries = items
            return items

    @staticmethod
    def _mark_roles(items: list[dict[str, Any]]) -> None:
        judged = [
            item
            for item in items
            if item["return_0s_pct"] is not None and item["return_30s_pct"] is not None
        ]
        hero = None
        if judged:
            # The hero is a positive 0s entry that is already negative at 30s.
            # If none clears the fidelity band, the sharpest decay still wins.
            decaying = [
                item
                for item in judged
                if item["return_0s_pct"] > 0 and item["return_30s_pct"] < 0
            ]
            measurable = [
                item
                for item in decaying
                if item["return_0s_pct"] > (item["fidelity_pct"] or 0.0) + 0.05
            ]
            pool = measurable or decaying or judged
            hero = max(
                pool,
                key=lambda item: (
                    item["return_0s_pct"] - item["return_30s_pct"],
                    item["return_0s_pct"],
                ),
            )
        survivor = None
        profitable = [
            item
            for item in judged
            if item is not hero and item["return_30s_pct"] > 0
        ]
        if profitable:
            survivor = max(profitable, key=lambda item: item["return_30s_pct"])
        for item in items:
            item["role"] = (
                "hero"
                if item is hero
                else "survivor"
                if item is survivor
                else "other"
            )
        order = {"hero": 0, "survivor": 1, "other": 2}
        items.sort(key=lambda item: order.get(item["role"], 9))

    # ----------------------------------------------------------- refreshing

    def _marker(self) -> Path:
        return self.root / ".last_refresh"

    def last_refresh(self) -> str | None:
        try:
            return self._marker().read_text(encoding="utf-8").strip() or None
        except OSError:
            return None

    def _mark_refresh(self, stamp: str) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self._marker().write_text(stamp, encoding="utf-8")
        except OSError:
            pass

    def refresh(
        self,
        settings: Any,
        client_factory: Callable[[], Any],
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        if not self._refresh_lock.acquire(blocking=False):
            return {"started": False, "reason": "busy"}
        report: dict[str, Any] = {"refreshed": [], "errors": {}, "skipped": 0}
        self.status.update(refreshing=True, last_error=None)
        try:
            now = self.clock()
            if not force:
                recent = _age_seconds(self.last_refresh(), now)
                if recent is not None and recent < self.ttl_s:
                    report["reason"] = "recent"
                    report["skipped"] = len(self._load_entries())
                    return report
            entries = list(self._load_entries().values())
            targets = [
                entry
                for entry in entries
                if force or not self.fresh(entry, now)
            ]
            report["skipped"] = len(entries) - len(targets)
            if not targets:
                return report
            client = None
            for entry in targets:
                wallet = entry.get("wallet") or ""
                try:
                    if client is None:
                        client = client_factory()
                    analysis = analyze_wallet(client, wallet, _options_for(entry, settings))
                except Exception as exc:  # noqa: BLE001 - background boundary
                    report["errors"][wallet] = str(exc)
                    self.status["last_error"] = str(exc)
                    if exc.__class__.__name__ in {
                        "ConfigError",
                        "CGPlanError",
                        "CGRateLimited",
                    }:
                        break
                    continue
                payload = {
                    "wallet": wallet,
                    "label": entry.get("label") or "",
                    "kind": entry.get("kind") or "",
                    "analyzed_at": analysis.analyzed_at,
                    "source": "live",
                    "cached_at": _iso(self.clock()),
                    "analysis": analysis.to_dict(),
                }
                _write_json(self.root / f"{wallet}.json", payload)
                report["refreshed"].append(wallet)
            self.status["last_refresh"] = _iso(self.clock())
            return report
        finally:
            self._entries = None
            self._summaries = None
            self.status["refreshing"] = False
            self.status["last_refresh"] = _iso(self.clock())
            self._mark_refresh(self.status["last_refresh"])
            self._refresh_lock.release()

    def refresh_async(
        self,
        settings: Any,
        client_factory: Callable[[], Any],
        *,
        force: bool = False,
    ) -> bool:
        with self._thread_lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            thread = threading.Thread(
                target=self.refresh,
                args=(settings, client_factory),
                kwargs={"force": force},
                daemon=True,
                name="benchmark-refresh",
            )
            self._thread = thread
            thread.start()
            return True
