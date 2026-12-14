"""Configuration loaded from the environment, with a tiny .env loader.

The CoinGecko key is read once here and passed to the API client only.
It is never written to logs, cache files, error messages or the frontend.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

PRO_API_BASE = "https://pro-api.coingecko.com/api/v3"
DEMO_API_BASE = "https://api.coingecko.com/api/v3"


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    api_key: str
    base_url: str = PRO_API_BASE
    api_header: str = "x-cg-pro-api-key"
    cache_dir: Path = PROJECT_ROOT / "data" / "cache"
    samples_dir: Path = PROJECT_ROOT / "samples"
    request_timeout: float = 20.0
    min_interval: float = 0.5
    max_retries: int = 4
    network: str = "solana"
    demo_mode: bool = False
    max_trades: int = 300
    max_candle_chunks: int = 120
    max_pools: int = 30
    max_fetch_pages: int = 10
    live_enabled: bool = False
    live_max_concurrent: int = 2
    live_rate_limit: int = 6
    live_job_timeout_s: float = 300.0
    trust_proxy: bool = False
    benchmark_ttl_s: float = 21600.0
    benchmark_prewarm: bool = True
    market_scan_ttl_s: float = 21600.0
    market_scan_wallets: int = 32
    market_scan_pools: int = 12
    market_scan_per_pool: int = 4
    market_scan_prewarm: bool = True
    token_scan_ttl_s: float = 3600.0
    token_scan_traders: int = 10
    token_scan_rate_limit: int = 4
    token_scan_max_concurrent: int = 2


def load_dotenv(path: Path | None = None) -> None:
    """Minimal KEY=VALUE loader. Existing environment variables win."""
    path = path or PROJECT_ROOT / ".env"
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip().strip('"').strip("'")
        if name and name not in os.environ:
            os.environ[name] = value


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}.") from exc


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}.") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be a boolean (1/0), got {raw!r}.")


def load_settings(require_key: bool = True) -> Settings:
    load_dotenv()

    plan = os.environ.get("CG_API_PLAN", "pro").strip().lower()
    if plan not in {"pro", "demo"}:
        raise ConfigError("CG_API_PLAN must be 'pro' or 'demo'.")

    demo_mode = _env_bool("DEMO_MODE", False)
    key = (
        os.environ.get("CG_API_KEY", "").strip()
        or os.environ.get("COINGECKO_API_KEY", "").strip()
        or os.environ.get("CG_PRO_KEY", "").strip()
    )
    if require_key and not demo_mode and not key:
        raise ConfigError(
            "CG_API_KEY is not set. Copy .env.example to .env and add your CoinGecko key, "
            "or set DEMO_MODE=1 to browse precomputed samples."
        )

    base_url = os.environ.get("CG_API_BASE", "").strip() or (
        PRO_API_BASE if plan == "pro" else DEMO_API_BASE
    )

    cache_raw = os.environ.get("CG_CACHE_DIR", "").strip()
    cache_dir = Path(cache_raw) if cache_raw else PROJECT_ROOT / "data" / "cache"
    if not cache_dir.is_absolute():
        cache_dir = (PROJECT_ROOT / cache_dir).resolve()

    samples_raw = os.environ.get("SAMPLES_DIR", "").strip()
    samples_dir = Path(samples_raw) if samples_raw else PROJECT_ROOT / "samples"
    if not samples_dir.is_absolute():
        samples_dir = (PROJECT_ROOT / samples_dir).resolve()

    # Live analyses spend CoinGecko quota, so they are only opened when a key
    # exists. LIVE_ENABLED=0 keeps the app demo-only even with a key present.
    live_raw = os.environ.get("LIVE_ENABLED", "").strip()
    live_enabled = _env_bool("LIVE_ENABLED", bool(key)) if live_raw else bool(key)

    default_interval = 0.2 if plan == "pro" else 0.5
    return Settings(
        api_key=key,
        base_url=base_url.rstrip("/"),
        api_header="x-cg-pro-api-key" if plan == "pro" else "x-cg-demo-api-key",
        cache_dir=cache_dir,
        samples_dir=samples_dir,
        request_timeout=_env_float("CG_TIMEOUT", 20.0),
        min_interval=_env_float("CG_MIN_INTERVAL", default_interval),
        max_retries=_env_int("CG_MAX_RETRIES", 4),
        network=os.environ.get("CG_NETWORK", "solana").strip() or "solana",
        demo_mode=demo_mode,
        max_trades=_env_int("MAX_TRADES", 300),
        max_candle_chunks=_env_int("MAX_CANDLE_CHUNKS", 120),
        max_pools=_env_int("MAX_POOLS", 30),
        max_fetch_pages=_env_int("MAX_FETCH_PAGES", 10),
        live_enabled=live_enabled,
        live_max_concurrent=max(1, _env_int("LIVE_MAX_CONCURRENT", 2)),
        live_rate_limit=max(1, _env_int("LIVE_RATE_LIMIT_PER_MIN", 6)),
        live_job_timeout_s=max(1.0, _env_float("LIVE_JOB_TIMEOUT_SECONDS", 300.0)),
        trust_proxy=_env_bool("TRUST_PROXY", False),
        benchmark_ttl_s=max(60.0, _env_float("BENCHMARK_TTL_SECONDS", 21600.0)),
        benchmark_prewarm=_env_bool("BENCHMARK_PREWARM", True),
        market_scan_ttl_s=max(60.0, _env_float("MARKET_SCAN_TTL_SECONDS", 21600.0)),
        market_scan_wallets=min(50, max(1, _env_int("MARKET_SCAN_WALLETS", 32))),
        market_scan_pools=min(20, max(1, _env_int("MARKET_SCAN_POOLS", 12))),
        market_scan_per_pool=min(10, max(1, _env_int("MARKET_SCAN_PER_POOL", 4))),
        market_scan_prewarm=_env_bool("MARKET_SCAN_PREWARM", True),
        token_scan_ttl_s=max(60.0, _env_float("TOKEN_SCAN_TTL_SECONDS", 3600.0)),
        token_scan_traders=min(10, max(1, _env_int("TOKEN_SCAN_TRADERS", 10))),
        token_scan_rate_limit=max(1, _env_int("TOKEN_SCAN_RATE_LIMIT", 4)),
        token_scan_max_concurrent=max(1, _env_int("TOKEN_SCAN_MAX_CONCURRENT", 2)),
    )
