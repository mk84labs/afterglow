"""On-disk JSON cache for CoinGecko responses.

One file per request key. Writes are atomic (temp file + os.replace), so a
crash or a concurrent reader never sees a half-written entry. Entries keep a
timestamp and TTL; expired entries are still readable so the client can fall
back to them when the API is rate limited or down.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CacheEntry:
    value: Any
    stored_at: float
    ttl: float
    descriptor: str = ""

    def is_fresh(self, now: float) -> bool:
        return self.ttl > 0 and (now - self.stored_at) < self.ttl


class JsonCache:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._write_lock = threading.Lock()

    @staticmethod
    def make_key(parts: dict[str, Any]) -> str:
        canonical = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _path(self, namespace: str, key: str) -> Path:
        safe = "".join(ch for ch in namespace if ch.isalnum() or ch in "-_") or "default"
        return self.root / safe / key[:2] / f"{key}.json"

    def get(self, namespace: str, key: str) -> CacheEntry | None:
        path = self._path(namespace, key)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            self._discard(path)
            return None
        try:
            return CacheEntry(
                value=raw["value"],
                stored_at=float(raw["stored_at"]),
                ttl=float(raw["ttl"]),
                descriptor=str(raw.get("descriptor", "")),
            )
        except (KeyError, TypeError, ValueError):
            self._discard(path)
            return None

    def put(
        self,
        namespace: str,
        key: str,
        value: Any,
        ttl: float,
        descriptor: str = "",
        now: float | None = None,
    ) -> None:
        if ttl <= 0:
            return
        path = self._path(namespace, key)
        payload = {
            "stored_at": time.time() if now is None else now,
            "ttl": ttl,
            "descriptor": descriptor[:200],
            "value": value,
        }
        with self._write_lock:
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

    def clear(self, namespace: str | None = None) -> int:
        target = self.root if namespace is None else self.root / namespace
        if not target.is_dir():
            return 0
        removed = 0
        for path in target.rglob("*.json"):
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
        return removed

    @staticmethod
    def _discard(path: Path) -> None:
        try:
            path.unlink()
        except OSError:
            pass
