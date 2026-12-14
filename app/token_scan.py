"""Token Trader Finder: recent buyers of one token, replayed at copy delays.

The pool search uses GeckoTerminal's public API (symbol or mint). Trades and
the copy-delay replay use the existing CoinGecko client. Results are cached
per query for an hour so a quick-pick chip or a shared link is instant.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from .analyzer import AnalyzeOptions, analyze_wallet, is_solana_address, verdict_for
from .cache import JsonCache
from .cg_client import CGError, CGPlanError, CGRateLimited, request_context
from .market_scan import _exchange_label
from .scoring import archetype_fields, breakeven, classify

logger = logging.getLogger("afterglow.token_scan")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

GECKO_BASE = "https://api.geckoterminal.com/api/v2"
GECKO_HEADERS = {
    "Accept": "application/json;version=20230302",
    "User-Agent": "Afterglow/1.0",
}
D = (0, 10, 30, 60, 300, 600)
TOKEN_DELAYS = (0, 5, 10, 30, 60, 300, 600)
MAX_TRADERS = 10
TOKEN_SCAN_TIMEOUT_S = 118.0
PARTIAL_CACHE_TTL_S = 3600.0
MIN_POOL_VOLUME_USD = 10_000.0
MAX_POOL_LIQUIDITY_VOLUME_RATIO = 1000.0
QUOTE_ASSET_SYMBOLS = frozenset(
    {
        "USDC", "USDT", "PYUSD", "USDS", "USDE", "DAI", "FDUSD", "TUSD",
        "USDP", "GUSD", "BUSD", "USDD", "USD1", "USDG", "EURC", "USD",
    }
)
QUOTE_ASSET_MINTS = {
    "So11111111111111111111111111111111111111112": "SOL",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT",
    "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo": "PYUSD",
    "USDSwr9ApdHk5bvJKMjzff41FfuX8bSxdKcR81vTwcA": "USDS",
    "DEkqHyPN7GMRJ5cArtQFAWefqbZKUJ87WTmq2BRYgFhar": "USDE",
    "EjmyN6qEC1Tf1JxiG1ae7UTJhUxSwk1TCWNWqxWV4J6o": "DAI",
}


class TokenScanError(RuntimeError):
    pass


def clean_query(value: str) -> str:
    text = (value or "").strip()
    return text[1:].strip() if text.startswith("$") else text


def quote_asset_symbol(value: str) -> str | None:
    """Return the display symbol when a query is a quote asset/stablecoin."""
    text = clean_query(value)
    if not text:
        return None
    if is_solana_address(text):
        return QUOTE_ASSET_MINTS.get(text)
    symbol = text.upper()
    if symbol in {"SOL", "WSOL"}:
        return "SOL"
    if symbol in QUOTE_ASSET_SYMBOLS:
        return symbol
    return None


def quote_asset_message(symbol: str) -> str:
    return (
        f"{symbol} is the quote asset of most pools, so there are no "
        f"'{symbol} buyers' to replay. Try a token like WIF or BONK."
    )


def _is_active_pool(pool: Mapping[str, Any]) -> bool:
    volume = _float(pool.get("volume_24h_usd"))
    liquidity = _float(pool.get("liquidity_usd"))
    if volume < MIN_POOL_VOLUME_USD:
        return False
    if liquidity > 0 and volume > 0 and liquidity / volume > MAX_POOL_LIQUIDITY_VOLUME_RATIO:
        return False
    return True


def _iso(ts: float | None = None) -> str:
    moment = datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc)
    return moment.isoformat(timespec="seconds")


def _get_json(
    path: str,
    params: Mapping[str, Any] | None = None,
    *,
    timeout: float = 20.0,
    retries: int = 3,
) -> dict[str, Any]:
    url = GECKO_BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    last_error: Exception | None = None
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        request = urllib.request.Request(url, headers=GECKO_HEADERS)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, dict):
                raise TokenScanError("GeckoTerminal returned an unexpected payload.")
            return payload
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code not in {429, 500, 502, 503, 504} or attempt == attempts - 1:
                raise TokenScanError(
                    f"GeckoTerminal returned HTTP {exc.code} for {path}."
                ) from exc
            time.sleep(1.0 + attempt)
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            last_error = exc
            if attempt == attempts - 1:
                raise TokenScanError("Cannot reach GeckoTerminal.") from exc
            time.sleep(1.0 + attempt)
    raise TokenScanError("Cannot reach GeckoTerminal.")


def _parse_pool(item: Mapping[str, Any]) -> dict[str, Any] | None:
    attributes = item.get("attributes") or {}
    relationships = item.get("relationships") or {}
    base = ((relationships.get("base_token") or {}).get("data") or {}).get("id") or ""
    if "_" not in base:
        return None
    base_mint = base.split("_", 1)[1]
    name = str(attributes.get("name") or "")
    pool = str(attributes.get("address") or "")
    identifier = str(item.get("id") or "")
    if not pool and "_" in identifier:
        pool = identifier.split("_", 1)[1]
    if not pool or not base_mint:
        return None
    volume = attributes.get("volume_usd") or {}
    return {
        "mint": base_mint,
        "pool": pool,
        "name": name,
        "symbol": name.split("/")[0].strip() if "/" in name else name,
        "liquidity_usd": _float(attributes.get("reserve_in_usd")),
        "volume_24h_usd": _float(
            volume.get("h24") if isinstance(volume, dict) else None
        ),
        "price_usd": _float(attributes.get("base_token_price_usd")),
    }


def suggest_tokens(query: str, *, limit: int = 6) -> list[dict[str, Any]]:
    """Token autocomplete: search pools, dedupe by base mint, keep the deepest pool."""
    text = clean_query(query)
    if len(text) < 2:
        return []
    names: dict[str, dict[str, Any]] = {}
    try:
        payload = _get_json(
            "/search/pools",
            {"query": text, "network": "solana", "page": 1, "include": "base_token"},
            timeout=5.0,
            retries=1,
        )
    except TokenScanError:
        # Names come from the included token records; without them the pool name
        # still yields the symbol, and autocomplete must stay responsive.
        payload = _get_json(
            "/search/pools",
            {"query": text, "network": "solana", "page": 1},
            timeout=5.0,
            retries=2,
        )
    for item in payload.get("included") or []:
        if not isinstance(item, dict) or item.get("type") != "token":
            continue
        identifier = str(item.get("id") or "")
        if "_" not in identifier:
            continue
        attributes = item.get("attributes") or {}
        names[identifier.split("_", 1)[1]] = {
            "name": str(attributes.get("name") or ""),
            "symbol": str(attributes.get("symbol") or ""),
            "image_url": str(attributes.get("image_url") or ""),
            "coingecko_coin_id": str(attributes.get("coingecko_coin_id") or ""),
        }
    best: dict[str, dict[str, Any]] = {}
    for item in payload.get("data") or []:
        pool = _parse_pool(item)
        if not pool:
            continue
        meta = names.get(pool["mint"]) or {}
        row = {
            "symbol": meta.get("symbol") or pool["symbol"],
            "name": meta.get("name") or pool["symbol"],
            "mint": pool["mint"],
            "image_url": meta.get("image_url") or "",
            "coingecko_coin_id": meta.get("coingecko_coin_id") or "",
            "verified": bool(meta.get("coingecko_coin_id")),
            "liquidity_usd": pool["liquidity_usd"],
            "volume_24h_usd": pool["volume_24h_usd"],
            "pool_address": pool["pool"],
        }
        current = best.get(pool["mint"])
        if current is None or (
            row["liquidity_usd"],
            row["volume_24h_usd"],
        ) > (
            current["liquidity_usd"],
            current["volume_24h_usd"],
        ):
            best[pool["mint"]] = row
    ordered = sorted(
        best.values(),
        key=lambda row: (
            row["volume_24h_usd"],
            row["liquidity_usd"],
            1 if row["verified"] else 0,
        ),
        reverse=True,
    )
    return ordered[:limit]


def search_token_pool(query: str) -> dict[str, Any]:
    """Highest-liquidity Solana pool whose base token matches the query."""
    text = clean_query(query)
    if not text:
        raise TokenScanError("Enter a token symbol or mint.")
    quote = quote_asset_symbol(text)
    if quote:
        raise TokenScanError(quote_asset_message(quote))
    mint = text if is_solana_address(text) else None
    pools: list[dict[str, Any]] = []
    if mint:
        try:
            payload = _get_json(
                f"/networks/solana/tokens/{mint}/pools", {"page": 1}
            )
            pools = [
                parsed
                for parsed in (_parse_pool(item) for item in payload.get("data") or [])
                if parsed
            ]
        except TokenScanError:
            pools = []
    if not pools:
        payload = _get_json(
            "/search/pools", {"query": text, "network": "solana", "page": 1}
        )
        pools = [
            parsed
            for parsed in (_parse_pool(item) for item in payload.get("data") or [])
            if parsed
        ]
    if not pools:
        raise TokenScanError(f"No active pool found for '{text}'.")
    pools = [pool for pool in pools if _is_active_pool(pool)]
    if not pools:
        raise TokenScanError(f"No active pool found for '{text}'.")

    needle = text.lower()

    def score(pool: dict[str, Any]) -> tuple[int, float, float]:
        match = (
            pool["mint"] == mint
            if mint
            else needle in pool["name"].lower()
            or needle in pool["symbol"].lower()
        )
        # Volume first: a high-reserve pool with $1.58 of daily volume is a
        # dead copycat, not the liquid market a trader means.
        return (1 if match else 0, pool["volume_24h_usd"], pool["liquidity_usd"])

    chosen = max(pools, key=score)
    pool_name = chosen["name"]
    symbol = chosen["symbol"] or "TOKEN"
    name = symbol
    image_url = ""
    coingecko_coin_id = ""
    try:
        metadata = _get_json(f"/networks/solana/tokens/{chosen['mint']}")
        attributes = metadata.get("data", {}).get("attributes") or {}
        symbol = str(attributes.get("symbol") or symbol)
        name = str(attributes.get("name") or symbol)
        image_url = str(attributes.get("image_url") or "")
        coingecko_coin_id = str(attributes.get("coingecko_coin_id") or "")
    except TokenScanError:
        pass
    return {
        **chosen,
        "symbol": symbol.lstrip("$").upper(),
        "name": name,
        "image_url": image_url,
        "coingecko_coin_id": coingecko_coin_id,
        "verified": bool(coingecko_coin_id),
        "pool_name": pool_name,
        "query": text,
    }


def recent_buyers(
    client: Any,
    *,
    pool: str,
    mint: str,
    limit: int = MAX_TRADERS,
    exclude: set[str] | None = None,
    hours: int = 24,
) -> list[dict[str, Any]]:
    now = int(time.time())
    start = now - hours * 3600
    try:
        trades = client.pool_trades(
            pool, start, now, per_page=300, max_pages=2, min_volume_usd=25.0
        ).data
    except CGError as exc:
        raise TokenScanError("Cannot read pool trades.") from exc

    exchange: set[str] = set()
    try:
        rows = client.top_traders(mint, traders=50).data
        for row in rows or []:
            wallet = str(row.get("address") or "")
            label = str(row.get("label") or row.get("name") or "")
            if wallet and _exchange_label(label):
                exchange.add(wallet)
    except CGError:
        pass

    totals: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"wallet": "", "volume_usd": 0.0, "trades": 0}
    )
    for trade in trades:
        if trade.get("kind") != "buy":
            continue
        wallet = str(trade.get("tx_from_address") or "")
        if (
            not is_solana_address(wallet)
            or wallet in exchange
            or (exclude and wallet in exclude)
        ):
            continue
        row = totals[wallet]
        row["wallet"] = wallet
        row["volume_usd"] += _float(trade.get("volume_in_usd"))
        row["trades"] += 1
    ranked = sorted(
        totals.values(), key=lambda row: (row["volume_usd"], row["trades"]), reverse=True
    )
    return ranked[:limit]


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


def _trimmed_analysis(data: dict[str, Any]) -> dict[str, Any]:
    keep = (
        "wallet",
        "network",
        "source",
        "analyzed_at",
        "window",
        "params",
        "trades",
        "pools_analyzed",
        "results",
        "common",
        "half_life_s",
        "half_life_robust_s",
        "half_life_bracket_s",
        "half_life_basis",
        "half_life_robust_base_usd",
        "fidelity",
        "bot",
        "verdict",
        "warnings",
        "outlier",
        "archetype",
        "archetype_key",
        "archetype_reason",
    )
    trimmed = {key: data[key] for key in keep if key in data}
    results = trimmed.get("results")
    if isinstance(results, list):
        trimmed["results"] = [
            {key: value for key, value in item.items() if key != "fills"}
            if isinstance(item, dict)
            else item
            for item in results
        ]
    return trimmed


def _breakeven_seconds(values: list[float | None]) -> float | None:
    result = breakeven(values, D)
    if result["kind"] == "dies" and result["seconds"] is not None:
        return round(float(result["seconds"]), 1)
    if result["kind"] == "survives":
        return 600.0
    if result["kind"] == "negative_at_zero":
        return 0.0
    return None


def build_token_scan(
    settings: Any,
    client: Any,
    query: str,
    *,
    exclude: set[str] | None = None,
    limit: int = MAX_TRADERS,
    search: Callable[[str], dict[str, Any]] | None = None,
    on_progress: Callable[[str, int, int], None] | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    def progress(
        stage: str,
        done: int,
        total: int,
        token_info: dict[str, Any] | None = None,
        partial: dict[str, Any] | None = None,
    ) -> None:
        if on_progress:
            if partial is not None:
                on_progress(stage, done, total, token_info, partial)
            elif token_info is not None:
                on_progress(stage, done, total, token_info)
            else:
                on_progress(stage, done, total)

    started = time.time()
    deadline = deadline if deadline is not None else time.monotonic() + TOKEN_SCAN_TIMEOUT_S
    stats_before = client.stats()
    progress("searching", 0, 0)
    token = (search or search_token_pool)(query)
    progress(
        "trades",
        0,
        0,
        {
            "symbol": token.get("symbol") or "",
            "name": token.get("name") or "",
            "mint": token.get("mint") or "",
            "image_url": token.get("image_url") or "",
            "coingecko_coin_id": token.get("coingecko_coin_id") or "",
            "verified": bool(token.get("coingecko_coin_id") or token.get("verified")),
            "pool": token.get("pool") or "",
            "pool_name": token.get("pool_name") or token.get("name") or "",
            "liquidity_usd": token.get("liquidity_usd"),
            "volume_24h_usd": token.get("volume_24h_usd"),
            "price_usd": token.get("price_usd"),
        },
    )
    buyers = recent_buyers(
        client,
        pool=token["pool"],
        mint=token["mint"],
        limit=limit,
        exclude=exclude,
    )
    warnings: list[str] = []
    rows: list[dict[str, Any]] = []
    options = AnalyzeOptions(
        delays=TOKEN_DELAYS,
        size_usd=1000.0,
        fee=0.003,
        days=7,
        max_trades=50,
        max_pools=3,
        max_candle_chunks=40,
        max_fetch_pages=3,
        token_filter=token["mint"],
        deadline_monotonic=deadline,
    )

    def sort_rows(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(
            items,
            key=lambda row: (
                row["net_30s"] is not None,
                row["net_30s"] if row["net_30s"] is not None else 0.0,
            ),
            reverse=True,
        )

    replayed = 0
    stop_reason: str | None = None
    progress("analyzing", 0, len(buyers))
    for index, buyer in enumerate(buyers, start=1):
        if time.monotonic() >= deadline:
            stop_reason = "time_cap"
            warnings.append("Token scan stopped at the 120s time cap.")
            progress("analyzing", index - 1, len(buyers), None, {"traders": sort_rows(rows)})
            break
        try:
            analysis = analyze_wallet(client, buyer["wallet"], options)
        except Exception as exc:  # noqa: BLE001 - one wallet must not kill the scan
            if isinstance(exc, TimeoutError) or time.monotonic() >= deadline:
                stop_reason = "time_cap"
                warnings.append("Token scan stopped at the 120s time cap.")
            elif isinstance(exc, CGRateLimited):
                stop_reason = "rate_limit"
                warnings.append("CoinGecko rate limit reached.")
            elif isinstance(exc, CGPlanError):
                stop_reason = "stopped"
                warnings.append(f"{buyer['wallet'][:6]}…: analysis stopped by plan limit")
            else:
                warnings.append(f"{buyer['wallet'][:6]}…: analysis failed")
            progress("analyzing", index - 1, len(buyers), None, {"traders": sort_rows(rows)})
            if isinstance(exc, (TimeoutError, CGRateLimited, CGPlanError)):
                break
            continue
        replayed = index
        data = analysis.to_dict()
        results = [row for row in (data.get("results") or []) if isinstance(row, dict)]
        if (analysis.trades_analyzed or 0) == 0:
            progress("analyzing", index, len(buyers), None, {"traders": sort_rows(rows)})
            continue
        p0 = _pct(results, 0)
        p5 = _pct(results, 5)
        p30 = _pct(results, 30)
        fidelity = (data.get("fidelity") or {}).get("median_error_pct")
        trades = data.get("trades") or {}
        common = data.get("common") or {}
        analyzed = int(trades.get("analyzed") or 0)
        common_trades = int(common.get("trades") or 0)
        coverage = (common_trades / analyzed * 100.0) if analyzed else 0.0
        data["verdict"] = data.get("verdict") or verdict_for(results, fidelity)
        data.update(archetype_fields(data))
        values = [_pct(results, delay) for delay in D]
        rows.append(
            {
                "wallet": data.get("wallet") or buyer["wallet"],
                "token": token["symbol"],
                "stamp": classify(p0, p30, fidelity, coverage),
                "archetype": data.get("archetype"),
                "archetype_key": data.get("archetype_key"),
                "archetype_reason": data.get("archetype_reason"),
                "net_0s": p0,
                "net_5s": p5,
                "net_30s": p30,
                "breakeven_s": _breakeven_seconds(values),
                "coverage_pct": round(coverage, 2),
                "trades_analyzed": analyzed,
                "outlier_share": (data.get("outlier") or {}).get("share"),
                "bot_like": bool((data.get("bot") or {}).get("is_bot_like")),
                "volume_usd": round(float(buyer.get("volume_usd") or 0.0), 2),
                "analysis": _trimmed_analysis(data),
            }
        )
        progress("analyzing", index, len(buyers), None, {"traders": sort_rows(rows)})

    rows[:] = sort_rows(rows)
    judged = [
        row
        for row in rows
        if row["net_5s"] is not None and row["net_30s"] is not None
    ]
    survive_5 = sum(1 for row in judged if row["net_5s"] > 0)
    survive_30 = sum(1 for row in judged if row["net_30s"] > 0)
    bot_like = sum(1 for row in rows if row["bot_like"])
    symbol = token["symbol"]
    if judged:
        label = (
            f"{survive_5} of {len(judged)} active traders on ${symbol} "
            "survive a 5s copy delay"
        )
        if survive_5 == 0 and stop_reason is None:
            label += (
                " — mostly bot/MEV flow"
                if bot_like * 2 >= len(judged)
                else " — no copyable edge in this sample"
            )
        tone = "bad" if survive_5 == 0 else "warn" if survive_5 < len(judged) else "good"
    else:
        label = (
            f"No active traders with priced swaps on ${symbol} — "
            "try a more active token like WIF or BONK."
        )
        tone = "muted"

    complete = stop_reason is None and not warnings and bool(rows)
    return {
        "ready": True,
        "complete": complete,
        "partial": stop_reason is not None,
        "stop_reason": stop_reason,
        "replayed": replayed,
        "total_traders": len(buyers),
        "source": "live",
        "query": clean_query(query),
        "updated_at": _iso(),
        "duration_s": round(time.time() - started, 1),
        "token": {
            "symbol": symbol,
            "name": token.get("name") or symbol,
            "mint": token["mint"],
            "image_url": token.get("image_url") or "",
            "coingecko_coin_id": token.get("coingecko_coin_id") or "",
            "verified": bool(token.get("coingecko_coin_id") or token.get("verified")),
            "pool": token["pool"],
            "pool_name": token.get("pool_name") or token.get("name") or "",
            "liquidity_usd": token.get("liquidity_usd"),
            "volume_24h_usd": token.get("volume_24h_usd"),
            "price_usd": token.get("price_usd"),
        },
        "verdict": {
            "label": label,
            "tone": tone,
            "survive_5s": survive_5,
            "survive_30s": survive_30,
            "judged": len(judged),
            "scanned": len(rows),
            "bot_like": bot_like,
        },
        "traders": rows,
        "window_hours": 24,
        "method": (
            "Recent 24h pool buyers, replayed with a 7-day token-filtered budget "
            "(50 trades, 3 pools, 40 candle chunks, delays 0/5/10/30/60/300/600)."
        ),
        "warnings": warnings,
        "api": client.stats_delta(stats_before),
    }


class TokenScanStore:
    def __init__(
        self,
        cache: JsonCache,
        ttl_s: float = 3600.0,
        clock: Callable[[], float] = time.time,
        max_concurrent: int = 2,
    ) -> None:
        self.cache = cache
        self.ttl_s = float(ttl_s)
        self.clock = clock
        self._memory: dict[str, tuple[dict[str, Any], float]] = {}
        self._progress: dict[str, dict[str, Any]] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._wallet_index: dict[str, tuple[dict[str, Any], float]] = {}
        self._aliases: dict[str, tuple[str, float]] = {}
        self._index_built = False
        self._lock = threading.RLock()
        self._slots = threading.BoundedSemaphore(max(1, max_concurrent))

    @staticmethod
    def _key(query: str) -> str:
        text = clean_query(query)
        # Symbols are case-insensitive; base58 mints are not.
        key_text = text if is_solana_address(text) else text.lower()
        return JsonCache.make_key({"q": key_text})

    @staticmethod
    def _mint_key(mint: str) -> str:
        return JsonCache.make_key({"mint": mint})

    def _resolved_key(self, query: str) -> str:
        """Use the resolved mint as the cache key once it is known."""
        text = clean_query(query)
        if is_solana_address(text):
            return self._mint_key(text)
        now = self.clock()
        with self._lock:
            self._ensure_index_locked(now)
            alias = self._aliases.get(text.lower())
            if alias is not None and alias[1] <= now:
                self._aliases.pop(text.lower(), None)
                alias = None
        return self._mint_key(alias[0]) if alias else self._key(text)

    def _index_scan_locked(self, scan: dict[str, Any], expiry: float) -> None:
        token = scan.get("token") or {}
        mint = str(token.get("mint") or "")
        if is_solana_address(mint):
            for alias in (
                scan.get("query"),
                token.get("symbol"),
                token.get("name"),
            ):
                text = clean_query(str(alias or "")).lower()
                if len(text) < 2:
                    continue
                current = self._aliases.get(text)
                if current is None or current[1] < expiry:
                    self._aliases[text] = (mint, expiry)
        for row in scan.get("traders") or []:
            if not isinstance(row, dict):
                continue
            wallet = row.get("wallet")
            if not isinstance(wallet, str) or not wallet:
                continue
            current = self._wallet_index.get(wallet)
            if current is None or current[1] < expiry:
                self._wallet_index[wallet] = (row, expiry)

    def _ensure_index_locked(self, now: float) -> None:
        if self._index_built:
            return
        self._index_built = True
        root = self.cache.root / "token_scan"
        if root.is_dir():
            for path in root.rglob("*.json"):
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                value = raw.get("value")
                if not isinstance(value, dict):
                    continue
                try:
                    stored_at = float(raw["stored_at"])
                    ttl = float(raw["ttl"])
                except (KeyError, TypeError, ValueError):
                    continue
                if ttl > 0 and now - stored_at < ttl:
                    self._index_scan_locked(value, stored_at + ttl)
        for value, stored_at in list(self._memory.values()):
            expiry = stored_at + self.ttl_s
            if now < expiry:
                self._index_scan_locked(value, expiry)

    def get(self, query: str) -> dict[str, Any] | None:
        key = self._resolved_key(query)
        now = self.clock()
        with self._lock:
            remembered = self._memory.get(key)
            if remembered is not None:
                if now - remembered[1] < self.ttl_s:
                    return remembered[0]
                self._memory.pop(key, None)
        entry = self.cache.get("token_scan", key)
        if entry is not None and entry.is_fresh(now):
            if not entry.value.get("partial"):
                with self._lock:
                    self._memory[key] = (entry.value, entry.stored_at)
            return entry.value
        legacy_key = self._key(query)
        if legacy_key != key:
            legacy = self.cache.get("token_scan", legacy_key)
            if legacy is not None and legacy.is_fresh(now):
                remaining = max(1.0, legacy.stored_at + legacy.ttl - now)
                self.cache.put("token_scan", key, legacy.value, remaining, now=now)
                with self._lock:
                    memory_age = self.ttl_s - min(self.ttl_s, remaining)
                    self._memory[key] = (legacy.value, now - memory_age)
                    self._index_scan_locked(legacy.value, now + remaining)
                return legacy.value
        return None

    def get_with_staleness(self, query: str) -> tuple[dict[str, Any], bool] | None:
        """Return (scan, fresh) and allow stale reads for SWR serving."""
        key = self._resolved_key(query)
        now = self.clock()
        with self._lock:
            remembered = self._memory.get(key)
            if remembered is not None:
                fresh = now - remembered[1] < self.ttl_s
                if fresh:
                    return remembered[0], True
        entry = self.cache.get("token_scan", key)
        if entry is not None:
            fresh = entry.is_fresh(now)
            if fresh and not entry.value.get("partial"):
                with self._lock:
                    self._memory[key] = (entry.value, entry.stored_at)
            return entry.value, fresh
        legacy_key = self._key(query)
        if legacy_key != key:
            legacy = self.cache.get("token_scan", legacy_key)
            if legacy is not None:
                fresh = legacy.is_fresh(now)
                if fresh:
                    remaining = max(1.0, legacy.stored_at + legacy.ttl - now)
                    self.cache.put("token_scan", key, legacy.value, remaining, now=now)
                    with self._lock:
                        memory_age = self.ttl_s - min(self.ttl_s, remaining)
                        self._memory[key] = (legacy.value, now - memory_age)
                        self._index_scan_locked(legacy.value, now + remaining)
                return legacy.value, fresh
        if remembered is not None:
            return remembered[0], False
        # Alias lookup can miss after TTL expiry; find a stale payload by symbol/mint.
        lookup = clean_query(query).lower()
        root = self.cache.root / "token_scan"
        if root.is_dir():
            for path in root.rglob("*.json"):
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    value = raw.get("value")
                except (OSError, ValueError):
                    continue
                if not isinstance(value, dict):
                    continue
                token = value.get("token") or {}
                if (
                    clean_query(str(value.get("query") or "")).lower() == lookup
                    or str(token.get("symbol") or "").strip().lstrip("$").lower() == lookup
                    or str(token.get("mint") or "") == clean_query(query)
                ):
                    return value, False
        return None

    def running_for(self, query: str) -> tuple[str, dict[str, Any]] | None:
        """Find an active scan for the same token by symbol or mint."""
        text = clean_query(query)
        lookup = text.lower()
        key_match = self._key(text)
        with self._lock:
            for key, raw in self._progress.items():
                thread = self._threads.get(key)
                alive = thread is not None and thread.is_alive()
                if not (raw.get("scanning") or alive):
                    continue
                token = raw.get("token") or {}
                mint = str(token.get("mint") or "")
                symbol = str(token.get("symbol") or "").strip().lstrip("$").lower()
                if mint == text or symbol == lookup or key == key_match:
                    data = dict(raw)
                    started = data.get("started_at")
                    if started:
                        data["elapsed_s"] = max(0, int(self.clock() - float(started)))
                    return key, data
        return None

    def scanning(self, query: str) -> bool:
        if self.running_for(query) is not None:
            return True
        key = self._resolved_key(query)
        with self._lock:
            thread = self._threads.get(key)
            return thread is not None and thread.is_alive()

    def progress(self, query: str) -> dict[str, Any]:
        running = self.running_for(query)
        if running is not None:
            return running[1]
        key = self._resolved_key(query)
        with self._lock:
            data = dict(
                self._progress.get(
                    key,
                    {
                        "scanning": False,
                        "stage": "idle",
                        "done": 0,
                        "total": 0,
                        "error": None,
                    },
                )
            )
        started = data.get("started_at")
        if data.get("scanning") and started:
            data["elapsed_s"] = max(0, int(self.clock() - float(started)))
        return data

    def find_wallet(self, wallet: str) -> dict[str, Any] | None:
        """Find a cached scan row for a wallet from the in-memory index."""
        now = self.clock()
        with self._lock:
            self._ensure_index_locked(now)
            entry = self._wallet_index.get(wallet)
            if entry is None:
                return None
            if entry[1] <= now:
                self._wallet_index.pop(wallet, None)
                return None
            return entry[0]

    def start(
        self,
        settings: Any,
        client_factory: Callable[[], Any],
        query: str,
        *,
        exclude: set[str] | None = None,
        limit: int = MAX_TRADERS,
        force: bool = False,
        priority: str = "user",
    ) -> str:
        key = self._resolved_key(query)
        if not force and self.get(query) is not None:
            return "cached"
        if self.running_for(query) is not None:
            return "scanning"
        with self._lock:
            thread = self._threads.get(key)
            if thread is not None and thread.is_alive():
                return "scanning"
            if not self._slots.acquire(blocking=False):
                return "busy"
            self._progress[key] = {
                "scanning": True,
                "stage": "searching",
                "done": 0,
                "total": 0,
                "error": None,
                "priority": priority,
                "started_at": self.clock(),
            }
            thread = threading.Thread(
                target=self._run,
                args=(settings, client_factory, query, exclude, limit, key, priority),
                daemon=True,
                name=f"token-scan-{key[:8]}",
            )
            self._threads[key] = thread
            thread.start()
        return "started"

    def _run(
        self,
        settings: Any,
        client_factory: Callable[[], Any],
        query: str,
        exclude: set[str] | None,
        limit: int,
        key: str,
        priority: str = "user",
    ) -> None:
        started_wall = time.time()
        deadline = time.monotonic() + TOKEN_SCAN_TIMEOUT_S
        metrics: dict[str, Any] = {"requests": 0, "wait_s": 0.0}
        def on_progress(
            stage: str,
            done: int,
            total: int,
            token_info: dict[str, Any] | None = None,
            partial: dict[str, Any] | None = None,
        ) -> None:
            update: dict[str, Any] = {
                "scanning": True,
                "stage": stage,
                "done": done,
                "total": total,
            }
            if token_info:
                update["token"] = token_info
            if partial is not None:
                update["traders"] = partial.get("traders") or []
            with self._lock:
                self._progress[key].update(update)

        log_query = clean_query(query)
        try:
            client = client_factory()
            with request_context(priority, deadline=deadline) as metrics:
                scan = build_token_scan(
                    settings,
                    client,
                    query,
                    exclude=exclude,
                    limit=limit,
                    on_progress=on_progress,
                    deadline=deadline,
                )
            scan["timing"] = {
                "priority": priority,
                "requests": int(metrics.get("requests", 0)),
                "wait_s": round(float(metrics.get("wait_s", 0.0)), 2),
                "duration_s": round(time.time() - started_wall, 2),
            }
            mint = str((scan.get("token") or {}).get("mint") or "")
            final_key = self._mint_key(mint) if is_solana_address(mint) else key
            now = self.clock()
            complete = scan.get("complete")
            if complete is None:
                complete = not scan.get("warnings")
            outcome = "complete"
            if complete:
                self.cache.put("token_scan", final_key, scan, self.ttl_s)
                with self._lock:
                    self._memory[final_key] = (scan, now)
                    self._index_scan_locked(scan, now + self.ttl_s)
                    self._progress[key].update(scanning=False, stage="done", error=None)
                    self._progress[key].pop("traders", None)
                    if final_key != key:
                        self._progress[final_key] = dict(self._progress[key])
            elif scan.get("partial"):
                existing = self.cache.get("token_scan", final_key)
                keep_existing = (
                    existing is not None
                    and existing.is_fresh(now)
                    and not (existing.value or {}).get("partial")
                )
                if keep_existing:
                    with self._lock:
                        self._progress[key].update(
                            scanning=False, stage="done", error=None
                        )
                        self._progress[key].pop("traders", None)
                        if final_key != key:
                            self._progress[final_key] = dict(self._progress[key])
                    outcome = "partial-kept-existing"
                else:
                    partial_ttl = min(self.ttl_s, PARTIAL_CACHE_TTL_S)
                    self.cache.put("token_scan", final_key, scan, partial_ttl)
                    with self._lock:
                        self._index_scan_locked(scan, now + partial_ttl)
                        self._progress[key].update(
                            scanning=False, stage="partial", error=None
                        )
                        self._progress[key].pop("traders", None)
                        if final_key != key:
                            self._progress[final_key] = dict(self._progress[key])
                    outcome = f"partial:{scan.get('stop_reason') or 'stopped'}"
            else:
                with self._lock:
                    remembered = self._memory.get(key) or self._memory.get(final_key)
                    has_cache = remembered is not None and now - remembered[1] < self.ttl_s
                    if not has_cache:
                        for candidate in (key, final_key):
                            existing = self.cache.get("token_scan", candidate)
                            if existing is not None and existing.is_fresh(now):
                                has_cache = True
                                break
                    if has_cache:
                        self._progress[key].update(
                            scanning=False, stage="partial", error=None
                        )
                        outcome = "incomplete-with-cache"
                    else:
                        self._progress[key].update(
                            scanning=False,
                            stage="error",
                            error="Token scan was incomplete; try again shortly.",
                        )
                        outcome = "incomplete"
                    self._progress[key].pop("traders", None)
            logger.info(
                "token-scan query=%s priority=%s outcome=%s replayed=%s/%s duration=%.1fs requests=%s wait=%.1fs stop=%s",
                log_query,
                priority,
                outcome,
                scan.get("replayed"),
                scan.get("total_traders"),
                time.time() - started_wall,
                scan["timing"]["requests"],
                scan["timing"]["wait_s"],
                scan.get("stop_reason") or "-",
            )
        except Exception as exc:  # noqa: BLE001 - background boundary
            message = (
                str(exc) if isinstance(exc, TokenScanError) else "Token scan failed."
            )
            with self._lock:
                self._progress[key].update(
                    scanning=False, stage="error", error=message
                )
                self._progress[key].pop("traders", None)
            logger.info(
                "token-scan query=%s priority=%s outcome=error duration=%.1fs requests=%s wait=%.1fs error=%s",
                log_query,
                priority,
                time.time() - started_wall,
                int(metrics.get("requests", 0)),
                round(float(metrics.get("wait_s", 0.0)), 2),
                message,
            )
        finally:
            self._slots.release()


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
