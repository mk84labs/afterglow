"""HTTP API for Afterglow (formerly Alpha Decay Meter).

Endpoints:
  GET  /api/health
  POST /api/analyze           -> {"job_id": ...}; the analysis runs in a thread
  GET  /api/jobs/{id}         -> status, stage, percent, result or error
  GET  /api/samples           -> precomputed sample metadata

Long analyses never hold an HTTP request open: proxies and CDNs cut requests
around 60 seconds, so the client polls a job instead.

Demo behaviour: with DEMO_MODE=1 the server never calls CoinGecko and serves
the precomputed samples. In live mode a missing key or a plan error (401/403)
also falls back to a sample when one exists, clearly marked.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .analyzer import (
    AnalyzeOptions,
    analyze_wallet,
    is_solana_address,
    verdict_for,
)
from .benchmarks import BenchmarkCache
from .cache import JsonCache
from .cg_client import (
    CGError,
    CGPlanError,
    CGRateLimited,
    CoinGeckoClient,
    request_context,
    user_work_active,
)
from .config import ConfigError, Settings, load_settings
from .demo import DemoError, DemoStore
from .guardrails import compute_guardrails
from .jobs import JobStore
from .scoring import archetype_fields, classify
from .market_scan import MarketScanStore, aggregate
from .timeutil import parse_timestamp
from .token_scan import (
    TokenScanError,
    TokenScanStore,
    logger as scan_logger,
    quote_asset_message,
    quote_asset_symbol,
    suggest_tokens,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"
PINNED_MARKET_SCAN_PATH = Path(__file__).resolve().with_name("pinned_market_scan.json")
_pinned_market_scan_cache: dict[str, Any] | None = None
_pinned_market_scan_loaded = False

app = FastAPI(title="Afterglow", description="How much profit survives when you copy a Solana wallet late? Replays real DEX trades at 0s-600s copy delays on 1-second CoinGecko candles.", version="0.1.0")

_settings: Settings | None = None
_client: CoinGeckoClient | None = None
_client_lock = threading.Lock()

_jobs = JobStore(
    ttl=float(os.environ.get("JOB_TTL_SECONDS", "1800")),
    max_finished=int(os.environ.get("JOB_MAX_FINISHED", "200")),
)

_benchmarks: BenchmarkCache | None = None
_benchmarks_lock = threading.Lock()
_market_scan: MarketScanStore | None = None
_market_scan_lock = threading.Lock()
_token_scan: TokenScanStore | None = None
_token_scan_lock = threading.Lock()

STAGE_PERCENT = {"trades": 15, "pools": 35, "candles": 55, "replay": 90}


class RateLimiter:
    """Fixed-window per-key limiter, in memory, one process."""

    def __init__(self, limit: int, window_s: float = 60.0, clock=time.monotonic):
        self.limit = max(1, int(limit))
        self.window_s = float(window_s)
        self.clock = clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = self.clock()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] >= self.window_s:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True


_live_slots: threading.BoundedSemaphore | None = None
_live_limiter: RateLimiter | None = None
_live_lock = threading.Lock()


def live_guard(settings: Settings) -> tuple[threading.BoundedSemaphore, RateLimiter]:
    global _live_slots, _live_limiter
    with _live_lock:
        if _live_slots is None:
            _live_slots = threading.BoundedSemaphore(settings.live_max_concurrent)
        if _live_limiter is None:
            _live_limiter = RateLimiter(settings.live_rate_limit)
        return _live_slots, _live_limiter


def reset_live_guard() -> None:
    global _live_slots, _live_limiter
    with _live_lock:
        _live_slots = None
        _live_limiter = None


_scan_limiter = RateLimiter(limit=2, window_s=600.0)
_suggest_limiter = RateLimiter(limit=30, window_s=60.0)
_cached_wallet_limiter = RateLimiter(limit=30, window_s=60.0)
_token_limiter: RateLimiter | None = None
_token_limiter_lock = threading.Lock()

# A forced Market Scan is expensive, so only one may start in this window
# across all clients; the per-IP limiter still applies on top.
MARKET_SCAN_REFRESH_COOLDOWN_S = 600.0
_market_refresh_lock = threading.Lock()
_market_refresh_last: float | None = None


def token_limiter(settings: Settings) -> RateLimiter:
    global _token_limiter
    with _token_limiter_lock:
        if _token_limiter is None or _token_limiter.limit != settings.token_scan_rate_limit:
            _token_limiter = RateLimiter(
                limit=settings.token_scan_rate_limit, window_s=600.0
            )
        return _token_limiter


def get_benchmarks() -> BenchmarkCache:
    global _benchmarks
    settings = get_settings()
    root = Path(settings.cache_dir).parent
    with _benchmarks_lock:
        if _benchmarks is None or _benchmarks.samples.root != Path(settings.samples_dir):
            _benchmarks = BenchmarkCache(
                DemoStore(settings.samples_dir),
                root / "benchmarks",
                ttl_s=settings.benchmark_ttl_s,
            )
        return _benchmarks


def reset_benchmarks() -> None:
    global _benchmarks
    with _benchmarks_lock:
        _benchmarks = None


def get_market_scan() -> MarketScanStore:
    global _market_scan
    settings = get_settings()
    live = settings.live_enabled and not settings.demo_mode and bool(settings.api_key)
    filename = "market_scan_live.json" if live and _pinned_market_scan() is not None else "market_scan.json"
    path = Path(settings.cache_dir).parent / filename
    with _market_scan_lock:
        if (
            _market_scan is None
            or _market_scan.path != path
            or _market_scan.ttl_s != settings.market_scan_ttl_s
        ):
            _market_scan = MarketScanStore(path, ttl_s=settings.market_scan_ttl_s)
        return _market_scan


def reset_market_scan() -> None:
    global _market_scan, _market_refresh_last
    with _market_scan_lock:
        _market_scan = None
    with _market_refresh_lock:
        _market_refresh_last = None


def get_token_scan_store() -> TokenScanStore:
    global _token_scan
    settings = get_settings()
    cache_dir = Path(settings.cache_dir)
    with _token_scan_lock:
        if (
            _token_scan is None
            or _token_scan.cache.root != cache_dir
            or _token_scan.ttl_s != settings.token_scan_ttl_s
        ):
            _token_scan = TokenScanStore(
                JsonCache(cache_dir),
                ttl_s=settings.token_scan_ttl_s,
                max_concurrent=settings.token_scan_max_concurrent,
            )
        return _token_scan


def reset_token_scan() -> None:
    global _token_scan, _token_limiter
    with _token_scan_lock:
        _token_scan = None
    with _token_limiter_lock:
        _token_limiter = None


TOKEN_PREWARM_QUERIES = ("BONK", "WIF", "JUP", "WEN", "POPCAT")
TOKEN_PREWARM_INTERVAL_S = 6 * 3600.0
TOKEN_PREWARM_STAGGER_S = 8.0
TOKEN_PREWARM_LOW_CREDIT_PAUSE_S = 1800.0
_token_prewarm_started = False
_token_prewarm_lock = threading.Lock()
_key_status_lock = threading.Lock()
_key_status_cache: dict[str, Any] = {"checked_at": 0.0, "data": None}
KEY_STATUS_TTL_S = 300.0
LOW_CREDIT_FRACTION = 0.10


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_key_status(raw: dict[str, Any]) -> dict[str, Any]:
    monthly = _number(raw.get("monthly_call_credit"))
    if monthly is None:
        monthly = _number(raw.get("api_key_monthly_call_credit"))
    used = _number(raw.get("current_total_monthly_calls"))
    if used is None:
        used = _number(raw.get("api_key_current_total_monthly_calls"))
    remaining = _number(raw.get("current_remaining_monthly_calls"))
    if remaining is None and monthly is not None and used is not None:
        remaining = max(0.0, monthly - used)
    limit = _number(raw.get("rate_limit_request_per_minute"))
    if limit is None:
        limit = _number(raw.get("api_key_rate_limit_request_per_minute"))
    low = False
    if monthly is not None and monthly > 0 and remaining is not None:
        low = (remaining / monthly) < LOW_CREDIT_FRACTION
    return {
        "plan": raw.get("plan"),
        "rate_limit_per_minute": int(limit) if limit is not None else None,
        "monthly_credits": int(monthly) if monthly is not None else None,
        "credits_used": int(used) if used is not None else None,
        "credits_remaining": int(remaining) if remaining is not None else None,
        "credits_low": bool(low),
        "unknown": monthly is None or remaining is None,
    }


def get_credit_status(force: bool = False) -> dict[str, Any]:
    settings = get_settings()
    live = settings.live_enabled and not settings.demo_mode and bool(settings.api_key)
    if not live:
        return {"plan": None, "credits_low": False, "unknown": True, "live": False}
    now = time.time()
    with _key_status_lock:
        cached = _key_status_cache.get("data")
        checked_at = float(_key_status_cache.get("checked_at") or 0.0)
        if not force and cached is not None and now - checked_at < KEY_STATUS_TTL_S:
            return {**cached, "live": True}
    try:
        raw = get_client().key_info()
        data = _parse_key_status(raw if isinstance(raw, dict) else {})
    except Exception as exc:  # noqa: BLE001 - guard must never break serving cached results
        with _key_status_lock:
            cached = _key_status_cache.get("data")
        if cached is not None:
            return {**cached, "live": True}
        return {"plan": None, "credits_low": False, "unknown": True, "error": type(exc).__name__, "live": True}
    with _key_status_lock:
        _key_status_cache["checked_at"] = now
        _key_status_cache["data"] = data
    return {**data, "live": True}


def reset_key_status() -> None:
    with _key_status_lock:
        _key_status_cache["checked_at"] = 0.0
        _key_status_cache["data"] = None


def _prewarm_token_query(query: str) -> None:
    settings = get_settings()
    live = settings.live_enabled and not settings.demo_mode and bool(settings.api_key)
    if not live or quote_asset_symbol(query):
        return
    credits = get_credit_status()
    if credits.get("credits_low"):
        scan_logger.info(
            "token-prewarm paused: low credits remaining=%s monthly=%s",
            credits.get("credits_remaining"),
            credits.get("monthly_credits"),
        )
        return
    while user_work_active():
        time.sleep(2.0)
    store = get_token_scan_store()
    if store.scanning(query):
        return
    state = ""
    for _ in range(4):
        if user_work_active():
            while user_work_active():
                time.sleep(2.0)
        state = store.start(
            settings,
            get_client,
            query,
            exclude=_curated_wallets(),
            limit=settings.token_scan_traders,
            force=True,
            priority="prewarm",
        )
        if state != "busy":
            break
        time.sleep(10.0)
    if state not in {"started", "scanning"}:
        return
    deadline = time.monotonic() + 15 * 60.0
    while time.monotonic() < deadline:
        if not store.scanning(query) and not store.progress(query).get("scanning"):
            break
        time.sleep(2.0)
    time.sleep(TOKEN_PREWARM_STAGGER_S)


def start_token_prewarm() -> None:
    global _token_prewarm_started
    with _token_prewarm_lock:
        if _token_prewarm_started:
            return
        _token_prewarm_started = True

    def worker() -> None:
        while True:
            try:
                settings = get_settings()
                live = settings.live_enabled and not settings.demo_mode and bool(settings.api_key)
                if live:
                    paused = bool(get_credit_status().get("credits_low"))
                    if paused:
                        scan_logger.info(
                            "token-prewarm paused: low monthly credits; serving cached results only"
                        )
                    else:
                        for query in TOKEN_PREWARM_QUERIES:
                            if get_credit_status().get("credits_low"):
                                scan_logger.info(
                                    "token-prewarm paused: low monthly credits; serving cached results only"
                                )
                                paused = True
                                break
                            try:
                                _prewarm_token_query(query)
                            except Exception:  # noqa: BLE001 - prewarm must never crash
                                time.sleep(TOKEN_PREWARM_STAGGER_S)
                    if paused:
                        time.sleep(TOKEN_PREWARM_LOW_CREDIT_PAUSE_S)
                        continue
            except Exception:  # noqa: BLE001 - background scheduler boundary
                pass
            time.sleep(TOKEN_PREWARM_INTERVAL_S)

    threading.Thread(target=worker, daemon=True, name="token-prewarm").start()


def reset_token_prewarm() -> None:
    global _token_prewarm_started
    with _token_prewarm_lock:
        _token_prewarm_started = False


def client_ip(request: Request, settings: Settings) -> str:
    if settings.trust_proxy:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _timeout_job(job_id: str) -> None:
    job = _jobs.get(job_id)
    if job is not None and job.status in {"queued", "running"}:
        _jobs.update(
            job_id,
            status="error",
            stage="error",
            percent=100,
            error={
                "code": "timeout",
                "message": "The analysis exceeded the live job time limit.",
            },
        )


class AnalyzeRequest(BaseModel):
    wallet: str = ""
    delays: list[int] | str | None = None
    size: float = 1000.0
    fee: float = 0.003
    days: int = 30
    max_trades: int | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = load_settings(require_key=False)
    return _settings


def get_client() -> CoinGeckoClient:
    global _client
    settings = get_settings()
    if not settings.api_key:
        raise ConfigError(
            "CG_API_KEY is missing. Add it to .env, or set DEMO_MODE=1 to browse "
            "precomputed samples."
        )
    with _client_lock:
        if _client is None:
            _client = CoinGeckoClient(settings)
    return _client


def fail(status: int, code: str, message: str, **extra: Any) -> JSONResponse:
    content: dict[str, Any] = {"error": {"code": code, "message": message}}
    content.update(extra)
    return JSONResponse(status_code=status, content=content)


def normalize_delays(value: list[int] | str | None) -> tuple[int, ...]:
    default = (0, 1, 2, 5, 10, 30, 60, 120, 300, 600)
    if value is None or value == "" or value == []:
        return default
    if isinstance(value, str):
        parts = [part.strip() for part in value.split(",") if part.strip()]
        if not parts:
            return default
        try:
            values = [int(part) for part in parts]
        except ValueError as exc:
            raise ValueError("Delays must be integers like 0,1,5.") from exc
    else:
        values = [int(item) for item in value]
    if not 1 <= len(values) <= 12:
        raise ValueError("delays must list between 1 and 12 values.")
    for delay in values:
        if not 0 <= delay <= 3600:
            raise ValueError("Delays must be between 0 and 3600 seconds.")
    return tuple(sorted(set(values)))


def demo_payload(
    sample: dict[str, Any],
    reason: str,
    *,
    requested_size: float | None = None,
) -> dict[str, Any]:
    analysis = dict(sample.get("analysis") or {})
    if "verdict" not in analysis:
        fidelity = analysis.get("fidelity") or {}
        analysis["verdict"] = verdict_for(
            analysis.get("results") or [], fidelity.get("median_error_pct")
        )
    analysis.update(archetype_fields(analysis))
    analysis.setdefault(
        "guardrails",
        compute_guardrails(analysis, archetype=analysis.get("archetype")),
    )
    params = analysis.get("params") or {}
    stored_size = params.get("size_usd")
    mismatch = (
        requested_size is not None
        and stored_size is not None
        and abs(float(requested_size) - float(stored_size)) > 1e-9
    )
    analysis["demo"] = {
        "enabled": True,
        "reason": reason,
        "label": sample.get("label") or "",
        "analyzed_at": sample.get("analyzed_at"),
        "fixed_params": True,
        "stored_size_usd": stored_size,
        "size_mismatch": mismatch,
        "note": "Bundled sample, frozen at its analysis time; replay numbers are shown as computed.",
    }
    analysis["served"] = {
        "kind": "cached",
        "source": "sample",
        "as_of": sample.get("analyzed_at"),
        "cached": True,
    }
    return analysis


def benchmark_payload(
    entry: dict[str, Any],
    *,
    requested_size: float | None = None,
) -> dict[str, Any]:
    """A benchmark wallet from the pre-warmed cache, in the job-result shape."""
    sample = {
        "analysis": entry.get("analysis") or {},
        "label": entry.get("label") or "",
        "analyzed_at": entry.get("analyzed_at"),
    }
    source = entry.get("source") or "sample"
    cached_at = entry.get("cached_at") or entry.get("analyzed_at")
    result = demo_payload(sample, "benchmark", requested_size=requested_size)
    result["demo"]["enabled"] = source == "sample"
    result["demo"]["cached_at"] = cached_at
    result["demo"]["note"] = (
        "Benchmark wallet served from the pre-warmed cache; a live refresh "
        "replaces it in the background when the cache is stale."
    )
    result["served"] = {
        "kind": "cached",
        "source": source,
        "as_of": cached_at,
        "cached": True,
    }
    return result


def _store() -> DemoStore:
    return DemoStore(get_settings().samples_dir)


def _load_sample(wallet: str) -> dict[str, Any] | None:
    store = _store()
    return store.load(wallet) if wallet else store.default()


def _sample_missing_error() -> dict[str, Any]:
    try:
        items = _store().list_samples()
    except DemoError as exc:
        return {"code": "demo_error", "message": str(exc)}
    if not items:
        return {
            "code": "demo_empty",
            "message": "DEMO_MODE is on but samples/ is empty. Run "
            "scripts/build_samples.py with an Analyst key, or turn demo mode off.",
        }
    return {
        "code": "demo_no_sample",
        "message": "This wallet has no precomputed sample. Pick one from the list.",
        "samples": items,
    }


def _job_error(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, ValueError):
        return {"code": "invalid_request", "message": str(exc)}
    if isinstance(exc, CGPlanError):
        return {"code": "plan_required", "message": str(exc)}
    if isinstance(exc, CGRateLimited):
        return {"code": "rate_limited", "message": str(exc)}
    if isinstance(exc, ConfigError):
        return {"code": "missing_key", "message": str(exc)}
    if isinstance(exc, DemoError):
        return {"code": "demo_error", "message": str(exc)}
    if isinstance(exc, CGError):
        return {"code": "upstream_error", "message": str(exc)}
    return {"code": "internal_error", "message": "Unexpected error while analyzing."}


def _accepted(job_id: str, status: str, reused: bool) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "status": status,
        "reused": reused,
        "status_url": f"/api/jobs/{job_id}",
    }


def _cancelled(job_id: str) -> bool:
    job = _jobs.get(job_id)
    return job is not None and job.status in {"error", "done"}


def _run_job(
    job_id: str,
    wallet: str,
    options: AnalyzeOptions,
    requested_size: float,
    *,
    holds_slot: bool = False,
) -> None:
    started = time.time()
    settings = get_settings()
    timer = threading.Timer(
        settings.live_job_timeout_s, _timeout_job, args=(job_id,)
    )
    timer.daemon = True
    timer.start()
    _jobs.update(job_id, status="running", stage="trades", percent=STAGE_PERCENT["trades"])

    def on_stage(stage: str) -> None:
        if stage in STAGE_PERCENT:
            _jobs.update(job_id, stage=stage, percent=STAGE_PERCENT[stage])

    metrics: dict[str, Any] = {"requests": 0, "wait_s": 0.0}
    try:
        try:
            client = get_client()
            with request_context("user") as metrics:
                analysis = analyze_wallet(client, wallet, options, on_stage=on_stage)
            scan_logger.info(
                "wallet-scan wallet=%s… outcome=complete duration=%.1fs requests=%s wait=%.1fs",
                wallet[:6],
                time.time() - started,
                int(metrics.get("requests", 0)),
                round(float(metrics.get("wait_s", 0.0)), 2),
            )
        except (ConfigError, CGPlanError, CGRateLimited) as exc:
            scan_logger.info(
                "wallet-scan wallet=%s… outcome=%s duration=%.1fs requests=%s wait=%.1fs",
                wallet[:6],
                type(exc).__name__,
                time.time() - started,
                int(metrics.get("requests", 0)),
                round(float(metrics.get("wait_s", 0.0)), 2),
            )
            if isinstance(exc, ConfigError):
                reason = "missing_key"
            elif isinstance(exc, CGPlanError):
                reason = "plan_required"
            else:
                reason = "rate_limited"
            try:
                sample = _load_sample(wallet)
            except DemoError as demo_exc:
                _jobs.update(
                    job_id,
                    status="error",
                    stage="error",
                    percent=100,
                    error={"code": "demo_error", "message": str(demo_exc)},
                )
                return
            if sample is not None:
                result = demo_payload(sample, reason, requested_size=requested_size)
                result["elapsed_ms"] = int((time.time() - started) * 1000)
                _jobs.update(job_id, status="done", stage="done", percent=100, result=result)
            else:
                _jobs.update(job_id, status="error", stage="error", percent=100, error=_job_error(exc))
            return
        except Exception as exc:  # noqa: BLE001 - job boundary, details stay out of logs
            _jobs.update(job_id, status="error", stage="error", percent=100, error=_job_error(exc))
            return

        # The timeout watchdog may have already closed the job; never overwrite
        # that error with a late success.
        if _cancelled(job_id):
            return

        if analysis.trades_analyzed == 0:
            _jobs.update(
                job_id,
                status="error",
                stage="error",
                percent=100,
                error={
                    "code": "no_trades",
                    "message": f"No trades found for this wallet in the last {options.days} days.",
                },
            )
            return

        result = analysis.to_dict()
        result.update(archetype_fields(result))
        result["guardrails"] = compute_guardrails(
            result, archetype=result.get("archetype")
        )
        result["demo"] = {"enabled": False}
        result["served"] = {
            "kind": "live",
            "source": "live",
            "as_of": analysis.analyzed_at,
            "cached": False,
        }
        result["elapsed_ms"] = int((time.time() - started) * 1000)
        if not _cancelled(job_id):
            _jobs.update(job_id, status="done", stage="done", percent=100, result=result)
    finally:
        timer.cancel()
        if holds_slot and _live_slots is not None:
            try:
                _live_slots.release()
            except ValueError:
                pass


@app.get("/api/health")
def health() -> dict[str, Any]:
    settings = get_settings()
    try:
        bench_status = get_benchmarks().status
    except Exception:  # noqa: BLE001 - health must always answer
        bench_status = {}
    try:
        scan_store = get_market_scan()
        scan_cache = scan_store.get()
        scan_state = {
            "ready": bool(scan_cache and scan_cache.get("wallets")),
            "updated_at": (scan_cache or {}).get("updated_at"),
            "scanning": scan_store.progress.get("scanning"),
        }
    except Exception:  # noqa: BLE001
        scan_state = {}
    return {
        "ok": True,
        "demo_mode": settings.demo_mode,
        "key_present": bool(settings.api_key),
        "live_enabled": settings.live_enabled and not settings.demo_mode,
        "network": settings.network,
        "benchmark_prewarm": bench_status,
        "market_scan": scan_state,
    }


def options_from_request(
    request: AnalyzeRequest, settings: Settings
) -> AnalyzeOptions:
    """Build the options, clamping anything the client may raise above limits."""
    delays = normalize_delays(request.delays)
    max_trades = settings.max_trades
    if request.max_trades is not None:
        max_trades = min(request.max_trades, settings.max_trades)
    return AnalyzeOptions(
        delays=delays,
        size_usd=request.size,
        fee=request.fee,
        days=request.days,
        max_trades=max_trades,
        max_pools=settings.max_pools,
        max_candle_chunks=settings.max_candle_chunks,
        max_fetch_pages=settings.max_fetch_pages,
    )


@app.post("/api/analyze")
def api_analyze_start(request: AnalyzeRequest, http_request: Request) -> Any:
    settings = get_settings()
    wallet = (request.wallet or "").strip()

    try:
        options = options_from_request(request, settings)
    except ValueError as exc:
        return fail(422, "invalid_request", str(exc))

    if wallet and not is_solana_address(wallet):
        return fail(422, "invalid_request", "That does not look like a Solana wallet address.")
    if not settings.demo_mode and not wallet:
        return fail(422, "invalid_request", "A wallet address is required.")

    # Benchmark wallets are read from the pre-warmed cache in every mode, so a
    # benchmark tab never waits on CoinGecko and never spends quota.
    benchmarks = get_benchmarks()
    entry = benchmarks.get(wallet) if wallet else benchmarks.default()
    if entry is not None:
        job, reused = _jobs.start(wallet or "__default__")
        if reused:
            return _accepted(job.id, job.status, True)
        result = benchmark_payload(entry, requested_size=request.size)
        result["elapsed_ms"] = 0
        _jobs.update(job.id, status="done", stage="done", percent=100, result=result)
        return _accepted(job.id, "done", False)

    if settings.demo_mode:
        job, reused = _jobs.start(wallet or "__default__")
        if reused:
            return _accepted(job.id, job.status, True)
        try:
            sample = _load_sample(wallet)
        except DemoError as exc:
            _jobs.update(
                job.id,
                status="error",
                stage="error",
                percent=100,
                error={"code": "demo_error", "message": str(exc)},
            )
            return _accepted(job.id, "error", False)
        if sample is None:
            _jobs.update(
                job.id, status="error", stage="error", percent=100, error=_sample_missing_error()
            )
            return _accepted(job.id, "error", False)
        result = demo_payload(sample, "demo_mode", requested_size=request.size)
        result["elapsed_ms"] = 0
        _jobs.update(job.id, status="done", stage="done", percent=100, result=result)
        return _accepted(job.id, "done", False)

    if not settings.live_enabled:
        return fail(
            503,
            "live_disabled",
            "Live analyses are disabled on this deployment. Set LIVE_ENABLED=1 "
            "with a CoinGecko key, or use DEMO_MODE=1 for the samples.",
        )

    slots, limiter = live_guard(settings)
    if not limiter.allow(client_ip(http_request, settings)):
        return fail(
            429,
            "rate_limited",
            f"Too many analyses from this address (limit "
            f"{settings.live_rate_limit}/minute). Try again in a minute.",
        )

    job, reused = _jobs.start(wallet)
    if not reused:
        if not slots.acquire(blocking=False):
            _jobs.update(
                job.id,
                status="error",
                stage="error",
                percent=100,
                error={
                    "code": "live_busy",
                    "message": "All live analysis slots are busy. Try again shortly.",
                },
            )
            return fail(
                503,
                "live_busy",
                "All live analysis slots are busy. Try again in a minute.",
            )
        threading.Thread(
            target=_run_job,
            args=(job.id, wallet, options, request.size),
            kwargs={"holds_slot": True},
            daemon=True,
            name=f"analyze-{job.id}",
        ).start()
    return _accepted(job.id, job.status, reused)


@app.get("/api/jobs/{job_id}")
def api_job(job_id: str) -> Any:
    job = _jobs.get(job_id)
    if job is None:
        return fail(404, "job_not_found", "Unknown or expired job.")
    return job.to_dict()


@app.get("/api/samples")
def api_samples() -> Any:
    settings = get_settings()
    try:
        items = get_benchmarks().summaries()
    except DemoError as exc:
        return fail(500, "demo_error", str(exc))
    except OSError as exc:
        return fail(500, "demo_error", str(exc))
    return {"demo_mode": settings.demo_mode, "samples": items}


@app.get("/api/samples/{wallet}")
def api_sample(wallet: str) -> Any:
    """Full precomputed analysis for one benchmark wallet (a local file read)."""
    entry = get_benchmarks().get(wallet)
    if entry is None:
        return fail(404, "sample_not_found", "No cached benchmark for this wallet.")
    return benchmark_payload(entry)


def _benchmark_scan() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for item in get_benchmarks().summaries():
        label = item["label"]
        if item["role"] == "hero":
            label = f"Hero · {label}"
        elif item["role"] == "survivor":
            label = f"Survivor · {label}"
        rows.append(
            {
                "wallet": item["wallet"],
                "label": label,
                "pnl_usd": None,
                "discovery": "benchmark",
                "token": "",
                "analyzed_at": item["analyzed_at"],
                "trades_analyzed": item["trades_analyzed"],
                "window_days": 30,
                "common_trades": item["common_trades"],
                "coverage_pct": item["coverage_pct"],
                "fidelity_pct": item["fidelity_pct"],
                "return_0s_pct": item["return_0s_pct"],
                "return_30s_pct": item["return_30s_pct"],
                "return_600s_pct": item["return_600s_pct"],
                "half_life_s": item["half_life_s"],
                "outlier_share": item.get("outlier_share"),
                "bot_like": item["bot_like"],
                "verdict": item["verdict"],
                "archetype": item.get("archetype"),
                "archetype_key": item.get("archetype_key"),
                "archetype_reason": item.get("archetype_reason"),
                "stamp": item["stamp"],
                "curve": item["curve"],
            }
        )
    return {
        "ready": True,
        "source": "benchmarks",
        "demo": True,
        "updated_at": None,
        "window_days": 30,
        "delays": [0, 10, 30, 60, 300, 600],
        "wallets": rows,
        "aggregate": aggregate(rows),
        "note": (
            "Live market scan is off on this deployment. These are the bundled "
            "benchmark wallets, not a live market sample."
        ),
        "progress": {"scanning": False, "stage": "idle", "done": len(rows), "total": len(rows)},
    }


def _curated_wallets() -> set[str]:
    try:
        return get_benchmarks().wallets()
    except Exception:  # noqa: BLE001 - never let a scan request fail on this
        return set()


def _filter_curated_wallets(scan: dict[str, Any], excluded: set[str]) -> dict[str, Any]:
    """A curated benchmark must never appear with a reduced-budget replay."""
    rows = [row for row in (scan.get("wallets") or []) if row.get("wallet") not in excluded]
    if len(rows) == len(scan.get("wallets") or []):
        return scan
    return {**scan, "wallets": rows, "aggregate": aggregate(rows)}


def _restamp_market_scan(scan: dict[str, Any]) -> dict[str, Any]:
    """Older cached scans may carry a stale stamp; the UI recomputes it, so must we."""
    rows: list[dict[str, Any]] = []
    for row in scan.get("wallets") or []:
        stamp = classify(
            row.get("return_0s_pct"),
            row.get("return_30s_pct"),
            row.get("fidelity_pct"),
            float(row.get("coverage_pct") or 0.0),
        )
        rows.append({**row, "stamp": stamp})
    restamped = aggregate(rows)
    stored = scan.get("aggregate")
    if isinstance(stored, dict) and isinstance(stored.get("headline"), str) and stored["headline"]:
        restamped["headline"] = stored["headline"]
    return {**scan, "wallets": rows, "aggregate": restamped}


def _pinned_market_scan() -> dict[str, Any] | None:
    """The frozen Market Scan snapshot served by default on the live site."""
    global _pinned_market_scan_cache, _pinned_market_scan_loaded
    if not _pinned_market_scan_loaded:
        try:
            payload = json.loads(PINNED_MARKET_SCAN_PATH.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("wallets"), list):
                _pinned_market_scan_cache = payload
        except (OSError, ValueError):
            _pinned_market_scan_cache = None
        _pinned_market_scan_loaded = True
    return _pinned_market_scan_cache


def _market_scan_payload(
    scan: dict[str, Any], store: MarketScanStore, *, stale: bool
) -> dict[str, Any]:
    """Serve the cached leaderboard and surface a failed refresh warning."""
    warning = store.progress.get("warning")
    payload = {**scan, "progress": store.progress}
    if warning:
        payload["warnings"] = [*(scan.get("warnings") or []), warning]
    payload["stale"] = stale
    return payload


def _restamp_token_scan(scan: dict[str, Any]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for row in scan.get("traders") or []:
        analysis = row.get("analysis") or {}
        fidelity = (analysis.get("fidelity") or {}).get("median_error_pct")
        stamp = classify(
            row.get("net_0s"),
            row.get("net_30s"),
            fidelity,
            float(row.get("coverage_pct") or 0.0),
        )
        slim = {**analysis}
        results = analysis.get("results")
        if isinstance(results, list):
            slim["results"] = [
                {key: value for key, value in item.items() if key != "fills"}
                if isinstance(item, dict)
                else item
                for item in results
            ]
        if stamp != row.get("stamp"):
            slim["stamp"] = stamp
        rows.append({**row, "stamp": stamp, "analysis": slim})
    return {**scan, "traders": rows}


def _live_market_scan_state(store: MarketScanStore, excluded: set[str]) -> dict[str, Any]:
    """Live-scan result/progress from the separate live cache (never the pinned snapshot)."""
    scanning = bool(store.scanning())
    cached = store.get()
    if cached and cached.get("ready") and not scanning:
        scan = _restamp_market_scan(_filter_curated_wallets(cached, excluded))
        payload = _market_scan_payload(scan, store, stale=not store.fresh())
        payload["pinned"] = False
        payload["live"] = True
        return payload
    progress = {**(store.progress or {}), "scanning": scanning}
    return {
        "ready": False,
        "source": "live",
        "pinned": False,
        "live": True,
        "scanning": scanning,
        "wallets": [],
        "progress": progress,
    }


@app.get("/api/cached-wallet/{wallet}")
def api_cached_wallet(wallet: str, http_request: Request) -> Any:
    """Resolve a ?wallet= permalink from the cached scans without a live replay."""
    settings = get_settings()
    if not _cached_wallet_limiter.allow(client_ip(http_request, settings)):
        return fail(
            429,
            "rate_limited",
            "Too many permalink lookups from this address. Try again in a minute.",
        )
    wallet = (wallet or "").strip()
    if not is_solana_address(wallet):
        return fail(422, "invalid_request", "That does not look like a Solana wallet address.")

    scan = get_market_scan().get()
    if scan:
        window_days = scan.get("window_days")
        for row in scan.get("wallets") or []:
            if row.get("wallet") != wallet:
                continue
            if row.get("window_days") is None and window_days:
                row = {**row, "window_days": window_days}
            row = {
                **row,
                "stamp": classify(
                    row.get("return_0s_pct"),
                    row.get("return_30s_pct"),
                    row.get("fidelity_pct"),
                    float(row.get("coverage_pct") or 0.0),
                ),
            }
            return {"source": "market_scan", "row": row}

    row = get_token_scan_store().find_wallet(wallet)
    if row is not None:
        return {"source": "token_scan", "row": row}
    return fail(404, "not_cached", "This wallet is not in a cached scan. Run a live analysis.")


@app.get("/api/market-scan")
def api_market_scan(http_request: Request, refresh: int = 0, live: int = 0) -> Any:
    settings = get_settings()
    live_mode = settings.live_enabled and not settings.demo_mode and bool(settings.api_key)
    if not live_mode:
        return _benchmark_scan()

    excluded = _curated_wallets()
    store = get_market_scan()
    pinned = _pinned_market_scan()
    pinned_active = pinned is not None and isinstance(store, MarketScanStore)

    # The tracked snapshot is the default live view. It is never overwritten:
    # manual RESCAN runs a real live scan in the separate live cache instead.
    if pinned_active and not refresh and not live:
        frozen = _restamp_market_scan(_filter_curated_wallets(pinned, excluded))
        payload = _market_scan_payload(frozen, store, stale=False)
        payload["pinned"] = True
        payload["live"] = False
        return payload

    if refresh:
        global _market_refresh_last
        # A scan already in flight gets the current state back without spending
        # a refresh token; a forced rescan cannot start more than once per
        # cooldown window regardless of client address.
        with _market_refresh_lock:
            if not store.scanning():
                now = time.monotonic()
                if (
                    _market_refresh_last is not None
                    and now - _market_refresh_last < MARKET_SCAN_REFRESH_COOLDOWN_S
                ):
                    return fail(
                        429,
                        "rate_limited",
                        "Market Scan refreshes are limited to one per 10 minutes.",
                    )
                if not _scan_limiter.allow(client_ip(http_request, settings)):
                    return fail(
                        429,
                        "rate_limited",
                        "Market Scan refreshes are limited to 2 per 10 minutes per address.",
                    )
                if store.start(settings, get_client, force=True, exclude=excluded):
                    _market_refresh_last = now
        return _live_market_scan_state(store, excluded)

    if live and (pinned_active or isinstance(store, MarketScanStore)):
        return _live_market_scan_state(store, excluded)

    cached = store.get()
    if cached and cached.get("ready"):
        cached = _restamp_market_scan(_filter_curated_wallets(cached, excluded))
        if not store.fresh() and pinned is None:
            store.start(settings, get_client, exclude=excluded)
        return _market_scan_payload(cached, store, stale=not store.fresh())

    store.start(settings, get_client, exclude=excluded)
    return {
        "ready": False,
        "source": "live",
        "scanning": store.progress.get("scanning"),
        "wallets": [],
        "progress": store.progress,
    }


TOKEN_QUERY_RE = re.compile(r"^[A-Za-z0-9$_.\- ]{1,64}$")
TOKEN_REFRESH_COOLDOWN_S = 60.0


def _token_age_seconds(scan: dict[str, Any]) -> float | None:
    stamp = parse_timestamp(scan.get("updated_at"))
    if stamp is None:
        return None
    return max(0.0, time.time() - stamp)


def _token_scan_cached(
    scan: dict[str, Any], progress: dict[str, Any], *, stale: bool = False
) -> dict[str, Any]:
    payload = _restamp_token_scan(scan)
    served = {
        "kind": "cached",
        "source": "token_scan",
        "as_of": payload.get("updated_at"),
        "cached": True,
    }
    if stale:
        served["stale"] = True
    return {
        **payload,
        "served": served,
        "progress": progress,
    }


_suggest_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_suggest_lock = threading.Lock()
SUGGEST_TTL_S = 60.0


def reset_token_suggest() -> None:
    with _suggest_lock:
        _suggest_cache.clear()


@app.get("/api/token-suggest")
def api_token_suggest(http_request: Request, q: str = "") -> Any:
    settings = get_settings()
    if not _suggest_limiter.allow(client_ip(http_request, settings)):
        return fail(
            429,
            "rate_limited",
            "Too many token lookups from this address. Try again in a minute.",
        )
    query = (q or "").strip().lstrip("$").strip()
    if len(query) < 2:
        return {"query": query, "tokens": []}
    if not TOKEN_QUERY_RE.fullmatch(query):
        return fail(422, "invalid_request", "Use a token symbol or Solana mint.")
    key = query.lower()
    now = time.time()
    with _suggest_lock:
        cached = _suggest_cache.get(key)
    if cached and now - cached[0] < SUGGEST_TTL_S:
        return {"query": query, "tokens": cached[1], "cached": True}
    try:
        tokens = suggest_tokens(query, limit=6)
    except TokenScanError as exc:
        return fail(502, "upstream_error", str(exc))
    with _suggest_lock:
        _suggest_cache[key] = (now, tokens)
        if len(_suggest_cache) > 200:
            oldest = min(_suggest_cache, key=lambda item: _suggest_cache[item][0])
            _suggest_cache.pop(oldest, None)
    return {"query": query, "tokens": tokens}


@app.get("/api/token-scan")
def api_token_scan(
    http_request: Request, q: str = "", refresh: int = 0
) -> Any:
    settings = get_settings()
    query = (q or "").strip()
    if not query or not TOKEN_QUERY_RE.fullmatch(query):
        return fail(
            422,
            "invalid_request",
            "Enter a token symbol or Solana mint (1-64 letters, digits, $, _, ., - or space).",
        )
    quote = quote_asset_symbol(query)
    if quote:
        return fail(422, "quote_asset", quote_asset_message(quote))
    store = get_token_scan_store()
    progress = store.progress(query)
    cached_info = (
        store.get_with_staleness(query)
        if hasattr(store, "get_with_staleness")
        else None
    )
    if cached_info is None and hasattr(store, "get"):
        fresh_cached = store.get(query)
        if fresh_cached is not None:
            cached_info = (fresh_cached, True)
    cached = cached_info[0] if cached_info else None
    cached_fresh = bool(cached_info[1]) if cached_info else False
    scanning_now = store.scanning(query) or progress.get("scanning")
    if (
        scanning_now
        and cached is not None
        and not refresh
        and progress.get("priority") == "prewarm"
    ):
        return _token_scan_cached(cached, progress, stale=not cached_fresh)
    # A running replay owns the response, even over a cached row: the UI shows
    # live progress instead of the stale ranking it is about to replace.
    if scanning_now:
        return {
            "ready": False,
            "source": "live",
            "scanning": True,
            "query": query,
            "progress": progress,
            "token": progress.get("token"),
        }
    if cached and not refresh:
        if not cached_fresh:
            credits = get_credit_status()
            if not credits.get("credits_low") and not user_work_active():
                try:
                    store.start(
                        settings,
                        get_client,
                        query,
                        exclude=_curated_wallets(),
                        limit=settings.token_scan_traders,
                        force=True,
                        priority="prewarm",
                    )
                except Exception:  # noqa: BLE001 - SWR refresh must not delay cached serving
                    pass
            return _token_scan_cached(cached, progress, stale=True)
        return _token_scan_cached(cached, progress)
    if cached:
        credits = get_credit_status()
        if credits.get("credits_low"):
            return _token_scan_cached(cached, progress, stale=not cached_fresh)
        age = _token_age_seconds(cached)
        partial_cached = bool(cached.get("partial") or cached.get("stop_reason"))
        # An unparseable updated_at is treated as fresh: a rescan could be
        # expensive, and a broken timestamp is not evidence that it is stale.
        if not partial_cached and (age is None or age < TOKEN_REFRESH_COOLDOWN_S):
            payload = _token_scan_cached(cached, progress)
            if age is None:
                payload["served"].update(refreshed_ago_s=0, note="Refreshed recently")
            else:
                shown = max(1, int(round(age)))
                payload["served"].update(
                    refreshed_ago_s=shown, note=f"Refreshed {shown}s ago"
                )
            return payload
    if progress.get("stage") == "error" and not refresh:
        return fail(
            422,
            "token_scan_error",
            progress.get("error") or "Token scan failed.",
            retryable=True,
        )

    live = settings.live_enabled and not settings.demo_mode and bool(settings.api_key)
    if not live:
        return fail(
            503,
            "live_disabled",
            "Token Scan needs a live CoinGecko key on this deployment.",
        )
    credits = get_credit_status()
    if credits.get("credits_low"):
        return fail(
            503,
            "credits_low",
            "CoinGecko monthly credits are low; live Token Scans are paused. "
            "Serving cached results only — try a cached token like BONK or WIF.",
        )
    limiter = token_limiter(settings)
    if not limiter.allow(client_ip(http_request, settings)):
        return fail(
            429,
            "rate_limited",
            f"Token scans are limited to {settings.token_scan_rate_limit} per 10 minutes per address.",
        )
    state = store.start(
        settings,
        get_client,
        query,
        exclude=_curated_wallets(),
        limit=settings.token_scan_traders,
        force=bool(refresh),
    )
    if state == "busy":
        return fail(
            503,
            "token_busy",
            "Two token scans are already running. Try again shortly.",
        )
    if state == "cached":
        cached = store.get(query)
        if cached:
            return _token_scan_cached(cached, store.progress(query))
    scan_progress = store.progress(query)
    return {
        "ready": False,
        "source": "live",
        "scanning": True,
        "query": query,
        "progress": scan_progress,
        "token": scan_progress.get("token"),
    }


@app.on_event("startup")
def startup_prewarm() -> None:
    """Load benchmark samples and warm the caches without blocking startup."""
    try:
        settings = get_settings()
    except ConfigError:
        return
    try:
        get_benchmarks().load()
    except Exception:  # noqa: BLE001 - a broken sample must not stop the server
        pass
    live = settings.live_enabled and not settings.demo_mode and bool(settings.api_key)
    if not live:
        return
    if settings.benchmark_prewarm:
        try:
            get_benchmarks().refresh_async(settings, get_client)
        except Exception:  # noqa: BLE001
            pass
    if settings.market_scan_prewarm and _pinned_market_scan() is None:
        try:
            get_market_scan().start(
                settings, get_client, exclude=get_benchmarks().wallets()
            )
        except Exception:  # noqa: BLE001
            pass
    try:
        start_token_prewarm()
    except Exception:  # noqa: BLE001 - prewarm must not block startup
        pass


if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


if __name__ == "__main__":  # python -m app.server
    import uvicorn

    uvicorn.run(
        app,
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
    )
