"""CoinGecko Onchain (GeckoTerminal) API client with retries and a disk cache.

Endpoints used (all verified against https://docs.coingecko.com):
  GET /onchain/networks/{network}/trending_pools
  GET /onchain/networks/{network}/pools/{address}
  GET /onchain/networks/{network}/pools/{address}/ohlcv/{timeframe}
  GET /onchain/networks/{network}/pools/{address}/trades/range
  GET /onchain/networks/{network}/wallets/{address}/trades

Wallet endpoints require an Analyst plan or above. OHLCV supports the
"second" timeframe with aggregate=1, which is what the replay engine uses.

Design notes:
  * The API key travels only in a request header. It never appears in URLs,
    cache files, exception text or result metadata.
  * 429s honour Retry-After and also widen a process-local minimum interval
    between calls, so a burst cannot repeatedly trip the limit.
  * Expired cache entries are served only when the API is retryably
    unavailable; the result is marked stale so callers can say so.
"""

from __future__ import annotations

import email.utils
import json
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable

from .cache import JsonCache
from .config import ConfigError, Settings, load_settings

API_TTL = 120
WALLET_TRADES_TTL = 90
POOL_TRADES_TTL = 90
POOL_INFO_TTL = 6 * 3600
OHLCV_TTL = 30 * 60
TRENDING_TTL = 5 * 60
NEW_POOLS_TTL = 60
TOP_TRADERS_TTL = 10 * 60

SECOND_CHUNK = 1000  # OHLCV limit for the "second" timeframe
MAX_WINDOW_DAYS = 30
MAX_RETRY_AFTER = 60.0

OHLCV_AGGREGATES = {
    "day": {1},
    "hour": {1, 4, 12},
    "minute": {1, 5, 15},
    "second": {1, 15, 30},
}


class _PriorityRequestQueue:
    """Single process-wide queue for CoinGecko requests.

    User scans (priority 0) always run before pre-warm (priority 1), and
    pre-warm may only dispatch when no user scan is active.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._waiters: list[tuple[int, int]] = []
        self._seq = 0
        self._busy = False
        self._user_work = 0

    def begin_user_work(self) -> None:
        with self._cond:
            self._user_work += 1
            self._cond.notify_all()

    def end_user_work(self) -> None:
        with self._cond:
            self._user_work = max(0, self._user_work - 1)
            self._cond.notify_all()

    def user_work_active(self) -> bool:
        with self._cond:
            return self._user_work > 0

    def acquire(self, rank: int, deadline: float | None) -> None:
        with self._cond:
            self._seq += 1
            token = (rank, self._seq)
            self._waiters.append(token)
            self._cond.notify_all()
            try:
                while True:
                    self._waiters.sort()
                    top = self._waiters[0]
                    allowed = top == token and not self._busy
                    if allowed and rank > 0:
                        if self._user_work > 0 or any(p == 0 for p, _ in self._waiters):
                            allowed = False
                    if allowed:
                        self._busy = True
                        return
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("Token scan time cap reached.")
                        self._cond.wait(max(0.0, min(remaining, 1.0)))
                    else:
                        self._cond.wait(1.0)
            finally:
                self._waiters.remove(token)
                self._cond.notify_all()

    def release(self) -> None:
        with self._cond:
            self._busy = False
            self._cond.notify_all()


_REQUEST_QUEUE = _PriorityRequestQueue()
_REQUEST_CONTEXT = threading.local()


def _context_priority() -> str:
    return getattr(_REQUEST_CONTEXT, "priority", "user")


def _context_deadline() -> float | None:
    return getattr(_REQUEST_CONTEXT, "deadline", None)


def _context_metrics() -> dict[str, Any] | None:
    return getattr(_REQUEST_CONTEXT, "metrics", None)


def _check_context_deadline() -> None:
    deadline = _context_deadline()
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("Token scan time cap reached.")


@contextmanager
def request_context(priority: str = "user", deadline: float | None = None):
    """Tag requests made by this thread so the shared queue can prioritize them."""
    prev_priority = getattr(_REQUEST_CONTEXT, "priority", "user")
    prev_deadline = getattr(_REQUEST_CONTEXT, "deadline", None)
    prev_metrics = getattr(_REQUEST_CONTEXT, "metrics", None)
    metrics: dict[str, Any] = {"requests": 0, "wait_s": 0.0}
    _REQUEST_CONTEXT.priority = priority
    _REQUEST_CONTEXT.deadline = deadline
    _REQUEST_CONTEXT.metrics = metrics
    is_user = priority != "prewarm"
    if is_user:
        _REQUEST_QUEUE.begin_user_work()
    try:
        yield metrics
    finally:
        if is_user:
            _REQUEST_QUEUE.end_user_work()
        _REQUEST_CONTEXT.priority = prev_priority
        _REQUEST_CONTEXT.deadline = prev_deadline
        _REQUEST_CONTEXT.metrics = prev_metrics


def user_work_active() -> bool:
    return _REQUEST_QUEUE.user_work_active()


class CGError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        endpoint: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.endpoint = endpoint
        self.retryable = retryable


class CGRateLimited(CGError):
    def __init__(self, message: str, **kwargs: Any) -> None:
        kwargs.setdefault("retryable", True)
        super().__init__(message, **kwargs)


class CGPlanError(CGError):
    """401/403: bad key or a plan that does not include the endpoint."""

    def __init__(self, message: str, *, status: int, endpoint: str | None = None) -> None:
        super().__init__(message, status=status, endpoint=endpoint, retryable=False)
        self.plan_required = True


@dataclass
class ClientStats:
    api_requests: int = 0
    cache_hits: int = 0
    rate_limited: int = 0
    stale_served: int = 0

    def snapshot(self) -> dict[str, int]:
        return {
            "api_requests": self.api_requests,
            "cache_hits": self.cache_hits,
            "rate_limited": self.rate_limited,
            "stale_served": self.stale_served,
        }


@dataclass
class ApiResult:
    data: Any
    cached: bool = False
    stale: bool = False
    as_of: float | None = None
    notes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RawResponse:
    status: int
    headers: dict[str, str]
    body: str


Transport = Callable[[str, dict[str, str], dict[str, Any]], RawResponse]


def _http_transport(
    url: str,
    headers: dict[str, str],
    params: dict[str, Any],
    timeout: float = 20.0,
) -> RawResponse:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params, safe=',')}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return RawResponse(response.status, dict(response.headers), response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        return RawResponse(exc.code, dict(exc.headers), body)


def _error_message(body: str) -> str:
    try:
        payload = json.loads(body)
    except ValueError:
        return body.strip()[:300]
    if isinstance(payload, dict):
        status = payload.get("status")
        if isinstance(status, dict) and status.get("error_message"):
            return str(status["error_message"])[:300]
        for key in ("error", "message", "detail"):
            if payload.get(key):
                return str(payload[key])[:300]
    return body.strip()[:300]


def _retry_after_seconds(headers: dict[str, str], now: float) -> float:
    raw = headers.get("Retry-After") or headers.get("retry-after")
    if not raw:
        return 0.0
    try:
        return min(max(float(raw), 0.0), MAX_RETRY_AFTER)
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(raw).timestamp()
        return min(max(when - now, 0.0), MAX_RETRY_AFTER)
    except (TypeError, ValueError):
        return 0.0


class CoinGeckoClient:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: Transport | None = None,
        cache: JsonCache | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings or load_settings()
        if not self.settings.api_key:
            raise ConfigError("A CoinGecko API key is required for onchain endpoints.")
        self.cache = cache or JsonCache(self.settings.cache_dir)
        self._transport = transport or (
            lambda url, headers, params: _http_transport(
                url, headers, params, self.settings.request_timeout
            )
        )
        self._sleep = sleeper
        self._clock = clock
        self._interval = max(self.settings.min_interval, 0.0)
        self._next_allowed = 0.0
        self._throttle_lock = threading.Lock()
        self._stats = ClientStats()
        self._stats_lock = threading.Lock()

    # -- request accounting ----------------------------------------------

    def stats(self) -> dict[str, int]:
        with self._stats_lock:
            return self._stats.snapshot()

    def stats_delta(self, before: dict[str, int]) -> dict[str, int]:
        after = self.stats()
        return {key: after[key] - before.get(key, 0) for key in after}

    def _bump(self, field_name: str) -> None:
        with self._stats_lock:
            setattr(self._stats, field_name, getattr(self._stats, field_name) + 1)

    # -- public endpoints -------------------------------------------------

    def key_info(self) -> dict[str, Any]:
        """CoinGecko `/key` plan/credit metadata (response cached by caller)."""
        result = self._request("key", {}, ttl=0.0, namespace="key_info")
        return result.data if isinstance(result.data, dict) else {}

    def trending_pools(
        self,
        network: str | None = None,
        *,
        duration: str = "24h",
        page: int = 1,
        include: tuple[str, ...] = ("base_token", "quote_token", "dex"),
    ) -> ApiResult:
        network = network or self.settings.network
        params = {
            "duration": duration,
            "page": page,
            "include": ",".join(include),
        }
        result = self._request(
            f"/onchain/networks/{network}/trending_pools",
            params,
            ttl=TRENDING_TTL,
            namespace="trending",
        )
        result.data = _unwrap(result.data)
        return result

    def new_pools(
        self,
        network: str | None = None,
        *,
        page: int = 1,
        include: tuple[str, ...] = ("base_token", "quote_token", "dex"),
    ) -> ApiResult:
        network = network or self.settings.network
        result = self._request(
            f"/onchain/networks/{network}/new_pools",
            {"page": page, "include": ",".join(include)},
            ttl=NEW_POOLS_TTL,
            namespace="new_pools",
        )
        result.data = _unwrap(result.data)
        return result

    def pool_info(
        self,
        pool_address: str,
        network: str | None = None,
        *,
        include: tuple[str, ...] = ("base_token", "quote_token"),
        composition: bool = True,
    ) -> ApiResult:
        network = network or self.settings.network
        params = {
            "include": ",".join(include),
            "include_composition": str(composition).lower(),
        }
        return self._request(
            f"/onchain/networks/{network}/pools/{pool_address}",
            params,
            ttl=POOL_INFO_TTL,
            namespace="pool_info",
        )

    def top_traders(
        self,
        token_address: str,
        network: str | None = None,
        *,
        traders: int | str = 20,
        sort: str = "realized_pnl_usd_desc",
        include_address_label: bool = True,
    ) -> ApiResult:
        """Top traders of a token, ranked by realized PnL by default.

        Beta endpoint; supports tokens launched after 2023-09-01 and excludes
        stablecoins and wrapped native tokens.
        """
        network = network or self.settings.network
        params = {
            "traders": traders,
            "sort": sort,
            "include_address_label": str(include_address_label).lower(),
        }
        result = self._request(
            f"/onchain/networks/{network}/tokens/{token_address}/top_traders",
            params,
            ttl=TOP_TRADERS_TTL,
            namespace="top_traders",
        )
        payload = result.data if isinstance(result.data, dict) else {}
        rows = ((payload.get("data") or {}).get("attributes") or {}).get("traders") or []
        result.data = rows
        return result

    def wallet_trades_page(
        self,
        address: str,
        start_ts: int,
        end_ts: int,
        *,
        network: str | None = None,
        cursor: str | None = None,
        token: str | None = None,
        per_page: int = 300,
        _ttl: float = WALLET_TRADES_TTL,
    ) -> ApiResult:
        network = network or self.settings.network
        start, end = self._check_window(start_ts, end_ts)
        params = {
            "from": start,
            "to": end,
            "per_page": per_page,
            "cursor": cursor,
            "token": token,
        }
        return self._request(
            f"/onchain/networks/{network}/wallets/{address}/trades",
            params,
            ttl=_ttl,
            namespace="wallet_trades",
        )

    def wallet_trades(
        self,
        address: str,
        start_ts: int,
        end_ts: int,
        *,
        network: str | None = None,
        token: str | None = None,
        per_page: int = 300,
        max_pages: int = 50,
        on_page: Callable[[int, int], None] | None = None,
    ) -> ApiResult:
        """Fetch every page of a wallet's trades in the window."""
        trades: list[dict[str, Any]] = []
        cursor: str | None = None
        pages = 0
        cached_pages = 0
        stale_pages = 0
        restarted = False
        fresh = False
        while pages < max_pages:
            try:
                result = self.wallet_trades_page(
                    address,
                    start_ts,
                    end_ts,
                    network=network,
                    cursor=cursor,
                    token=token,
                    per_page=per_page,
                    _ttl=0.0 if fresh else WALLET_TRADES_TTL,
                )
            except CGError as exc:
                if not restarted and cursor and "invalid cursor" in str(exc).lower():
                    restarted = True
                    fresh = True
                    cursor = None
                    trades = []
                    pages = 0
                    cached_pages = 0
                    stale_pages = 0
                    continue
                raise
            fresh = False
            pages += 1
            cached_pages += int(result.cached)
            stale_pages += int(result.stale)
            data = result.data if isinstance(result.data, dict) else {}
            for item in data.get("data") or []:
                attributes = item.get("attributes") if isinstance(item, dict) else None
                if isinstance(attributes, dict):
                    trades.append(attributes)
            cursor = (data.get("meta") or {}).get("next_cursor")
            if on_page:
                on_page(pages, len(trades))
            if not cursor:
                break
        return ApiResult(
            trades,
            cached=pages > 0 and cached_pages == pages,
            stale=stale_pages > 0,
            notes={
                "pages": pages,
                "cached_pages": cached_pages,
                "stale_pages": stale_pages,
                "complete": cursor is None,
            },
        )

    def pool_trades_page(
        self,
        pool_address: str,
        start_ts: int,
        end_ts: int,
        *,
        network: str | None = None,
        cursor: str | None = None,
        per_page: int = 300,
        min_volume_usd: float = 0.0,
        _ttl: float = POOL_TRADES_TTL,
    ) -> ApiResult:
        network = network or self.settings.network
        start, end = self._check_window(start_ts, end_ts)
        params = {
            "from": start,
            "to": end,
            "per_page": per_page,
            "cursor": cursor,
            "trade_volume_in_usd_greater_than": min_volume_usd,
        }
        return self._request(
            f"/onchain/networks/{network}/pools/{pool_address}/trades/range",
            params,
            ttl=_ttl,
            namespace="pool_trades",
        )

    def pool_trades(
        self,
        pool_address: str,
        start_ts: int,
        end_ts: int,
        *,
        network: str | None = None,
        per_page: int = 300,
        max_pages: int = 10,
        min_volume_usd: float = 0.0,
    ) -> ApiResult:
        trades: list[dict[str, Any]] = []
        cursor: str | None = None
        pages = 0
        cached_pages = 0
        stale_pages = 0
        restarted = False
        fresh = False
        while pages < max_pages:
            try:
                result = self.pool_trades_page(
                    pool_address,
                    start_ts,
                    end_ts,
                    network=network,
                    cursor=cursor,
                    per_page=per_page,
                    min_volume_usd=min_volume_usd,
                    _ttl=0.0 if fresh else POOL_TRADES_TTL,
                )
            except CGError as exc:
                if not restarted and cursor and "invalid cursor" in str(exc).lower():
                    restarted = True
                    fresh = True
                    cursor = None
                    trades = []
                    pages = 0
                    cached_pages = 0
                    stale_pages = 0
                    continue
                raise
            fresh = False
            pages += 1
            cached_pages += int(result.cached)
            stale_pages += int(result.stale)
            data = result.data if isinstance(result.data, dict) else {}
            for item in data.get("data") or []:
                attributes = item.get("attributes") if isinstance(item, dict) else None
                if isinstance(attributes, dict):
                    trades.append(attributes)
            cursor = (data.get("meta") or {}).get("next_cursor")
            if not cursor:
                break
        return ApiResult(
            trades,
            cached=pages > 0 and cached_pages == pages,
            stale=stale_pages > 0,
            notes={"pages": pages, "complete": cursor is None},
        )

    def ohlcv(
        self,
        pool_address: str,
        *,
        timeframe: str = "second",
        aggregate: int = 1,
        before_timestamp: int | None = None,
        limit: int = 1000,
        currency: str = "usd",
        token: str = "base",
        include_empty_intervals: bool = False,
        network: str | None = None,
        _ttl: float = OHLCV_TTL,
    ) -> ApiResult:
        allowed = OHLCV_AGGREGATES.get(timeframe)
        if allowed is None:
            raise ValueError(f"Unsupported timeframe {timeframe!r}.")
        if aggregate not in allowed:
            raise ValueError(f"aggregate={aggregate} is not valid for {timeframe}.")
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000.")
        network = network or self.settings.network
        params = {
            "aggregate": aggregate,
            "before_timestamp": before_timestamp,
            "limit": limit,
            "currency": currency,
            "token": token,
            "include_empty_intervals": str(include_empty_intervals).lower(),
        }
        result = self._request(
            f"/onchain/networks/{network}/pools/{pool_address}/ohlcv/{timeframe}",
            params,
            ttl=_ttl,
            namespace="ohlcv",
        )
        payload = result.data if isinstance(result.data, dict) else {}
        rows = ((payload.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
        result.data = rows
        return result

    def ohlcv_chunks(
        self,
        pool_address: str,
        chunks: list[int] | set[int] | range,
        *,
        network: str | None = None,
        now_ts: int | None = None,
    ) -> ApiResult:
        """Fetch each requested 1000-second chunk exactly once, newest data merged.

        Duplicate chunks collapse, so callers can pass overlapping trade
        windows without spending extra API calls.
        """
        now = self._now() if now_ts is None else int(now_ts)
        unique = sorted({int(chunk) for chunk in chunks})
        candles: dict[int, list[Any]] = {}
        fetched = 0
        all_cached = True
        any_stale = False
        for chunk in unique:
            chunk_start = chunk * SECOND_CHUNK
            if chunk_start > now:
                continue
            chunk_end = chunk_start + SECOND_CHUNK - 1
            before = min(chunk_end, now)
            complete = chunk_end < now
            result = self.ohlcv(
                pool_address,
                before_timestamp=before,
                limit=SECOND_CHUNK,
                network=network,
                _ttl=OHLCV_TTL if complete else 0.0,
            )
            fetched += 1
            all_cached = all_cached and result.cached
            any_stale = any_stale or result.stale
            for row in result.data or []:
                if isinstance(row, list) and row:
                    candles[int(row[0])] = row
        return ApiResult(
            [candles[ts] for ts in sorted(candles)],
            cached=all_cached,
            stale=any_stale,
            notes={"chunks": fetched, "requests": fetched},
        )

    # -- internals --------------------------------------------------------

    def _now(self) -> int:
        return int(self._clock())

    def _check_window(self, start_ts: int, end_ts: int) -> tuple[int, int]:
        start = int(start_ts)
        end = min(int(end_ts), self._now())
        if end <= start:
            raise ValueError("Time window is empty.")
        if end - start > MAX_WINDOW_DAYS * 86400:
            raise ValueError(f"CoinGecko allows at most a {MAX_WINDOW_DAYS}-day window.")
        return start, end

    def _request(
        self,
        path: str,
        params: dict[str, Any],
        *,
        ttl: float,
        namespace: str,
    ) -> ApiResult:
        _check_context_deadline()
        clean = {key: value for key, value in params.items() if value is not None}
        key = JsonCache.make_key({"endpoint": path, "params": clean})
        entry = self.cache.get(namespace, key) if ttl > 0 else None
        now = self._clock()
        if entry is not None and entry.is_fresh(now):
            self._bump("cache_hits")
            return ApiResult(entry.value, cached=True, as_of=entry.stored_at)

        try:
            payload = self._fetch(path, clean)
        except CGError as exc:
            if entry is not None and exc.retryable:
                self._bump("stale_served")
                return ApiResult(
                    entry.value,
                    cached=True,
                    stale=True,
                    as_of=entry.stored_at,
                    notes={"warning": str(exc)},
                )
            raise

        if ttl > 0:
            self.cache.put(namespace, key, payload, ttl, descriptor=path, now=now)
        return ApiResult(payload, as_of=now)

    def _fetch(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        base = self.settings.base_url.rstrip("/")
        url = f"{base}/{path.lstrip('/')}"
        headers = {
            "accept": "application/json",
            "user-agent": "afterglow/0.1",
            self.settings.api_header: self.settings.api_key,
        }
        attempts = self.settings.max_retries + 1
        rank = 0 if _context_priority() != "prewarm" else 1
        for attempt in range(attempts):
            _check_context_deadline()
            metrics = _context_metrics()
            deadline = _context_deadline()
            queued_at = time.monotonic()
            _REQUEST_QUEUE.acquire(rank, deadline)
            response = None
            network_error: OSError | None = None
            try:
                queue_wait = time.monotonic() - queued_at
                slot_wait = self._wait_for_slot(deadline=deadline)
                _check_context_deadline()
                if metrics is not None:
                    metrics["wait_s"] = float(metrics.get("wait_s", 0.0)) + queue_wait + slot_wait
                self._bump("api_requests")
                if metrics is not None:
                    metrics["requests"] = int(metrics.get("requests", 0)) + 1
                try:
                    response = self._transport(url, headers, params)
                except OSError as exc:
                    network_error = exc
            finally:
                _REQUEST_QUEUE.release()
            if network_error is not None:
                if attempt + 1 >= attempts:
                    raise CGError(
                        f"Network error while contacting CoinGecko: {type(network_error).__name__}.",
                        endpoint=path,
                        retryable=True,
                    ) from network_error
                self._sleep_deadline(self._backoff(attempt))
                continue

            if response.status == 200:
                try:
                    payload = json.loads(response.body)
                except ValueError as exc:
                    raise CGError(
                        "CoinGecko returned a non-JSON response.",
                        status=response.status,
                        endpoint=path,
                    ) from exc
                if not isinstance(payload, dict):
                    raise CGError(
                        "Unexpected CoinGecko response shape.",
                        status=response.status,
                        endpoint=path,
                    )
                self._relax_interval()
                return payload

            if response.status == 429:
                self._bump("rate_limited")
                self._grow_interval()
                if attempt + 1 >= attempts:
                    raise CGRateLimited(
                        "CoinGecko rate limit reached. Try again in a minute.",
                        status=429,
                        endpoint=path,
                    )
                retry_after = _retry_after_seconds(response.headers, self._clock())
                self._sleep_deadline(max(self._backoff(attempt), retry_after))
                continue

            if 500 <= response.status < 600:
                if attempt + 1 >= attempts:
                    raise CGError(
                        f"CoinGecko server error (HTTP {response.status}).",
                        status=response.status,
                        endpoint=path,
                        retryable=True,
                    )
                self._sleep_deadline(self._backoff(attempt))
                continue

            detail = _error_message(response.body)
            if response.status in (401, 403):
                if response.status == 401:
                    message = "CoinGecko rejected the API key (HTTP 401)."
                else:
                    message = (
                        "This CoinGecko endpoint is not included in your plan (HTTP 403). "
                        "Wallet endpoints require the Analyst plan or above."
                    )
                if detail and detail.lower() not in message.lower():
                    message = f"{message} {detail}"
                raise CGPlanError(message, status=response.status, endpoint=path)

            raise CGError(
                detail or f"CoinGecko request failed (HTTP {response.status}).",
                status=response.status,
                endpoint=path,
            )

        raise CGError("CoinGecko request failed after retries.", endpoint=path, retryable=True)

    def _backoff(self, attempt: int) -> float:
        return min(2.0**attempt + random.uniform(0.0, 0.5), 30.0)

    def _sleep_deadline(self, seconds: float) -> None:
        deadline = _context_deadline()
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Token scan time cap reached.")
            if seconds >= remaining:
                self._sleep(max(0.0, remaining))
                raise TimeoutError("Token scan time cap reached.")
        self._sleep(seconds)

    def _wait_for_slot(self, deadline: float | None = None) -> float:
        waited = 0.0
        with self._throttle_lock:
            wait = self._next_allowed - self._clock()
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Token scan time cap reached.")
                if wait > 0 and wait >= remaining:
                    self._sleep(max(0.0, remaining))
                    raise TimeoutError("Token scan time cap reached.")
            if wait > 0:
                self._sleep(wait)
                waited = wait
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("Token scan time cap reached.")
            self._next_allowed = self._clock() + self._interval
        return waited

    def _grow_interval(self) -> None:
        self._interval = min(max(self._interval * 1.5, 1.0), 10.0)

    def _relax_interval(self) -> None:
        self._interval = max(self.settings.min_interval, self._interval * 0.9)


def _unwrap(payload: dict[str, Any]) -> list[dict[str, Any]]:
    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


if __name__ == "__main__":  # tiny smoke test: python -m app.cg_client
    client = CoinGeckoClient()
    trending = client.trending_pools()
    print(f"trending pools: {len(trending.data)} (cached={trending.cached})")
    for pool in trending.data[:5]:
        attributes = pool.get("attributes", {})
        print(f"  {attributes.get('name')}  {attributes.get('address')}")
