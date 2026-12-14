"""Precomputed analysis samples served when live API access is unavailable.

A sample is one JSON file plus an entry in samples/index.json:

    {
      "wallet": "<address>",
      "label": "Short name",
      "analyzed_at": "2026-12-09T10:00:00+00:00",
      "source": "coingecko",
      "analysis": { ... same shape as the /api/analyze result ... }
    }

Samples are produced by scripts/build_samples.py with a real key.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class DemoError(RuntimeError):
    pass


class DemoStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def list_samples(self) -> list[dict[str, Any]]:
        index_path = self.root / "index.json"
        if not index_path.is_file():
            return []
        try:
            payload = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DemoError(f"Cannot read {index_path.name}: {exc}") from exc
        items = payload.get("samples") if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            return []
        return [
            item
            for item in items
            if isinstance(item, dict) and isinstance(item.get("wallet"), str)
        ]

    def load(self, wallet: str) -> dict[str, Any] | None:
        wallet = (wallet or "").strip()
        if not wallet:
            return None
        for entry in self.list_samples():
            if entry["wallet"] == wallet:
                return self._read(entry.get("file") or f"{wallet}.json")
        if (self.root / f"{wallet}.json").is_file():
            return self._read(f"{wallet}.json")
        return None

    def default(self) -> dict[str, Any] | None:
        entries = self.list_samples()
        if not entries:
            return None
        return self._read(entries[0].get("file") or f"{entries[0]['wallet']}.json")

    def read(self, name: str) -> dict[str, Any]:
        return self._read(name)

    def _read(self, name: str) -> dict[str, Any]:
        if Path(name).name != name:
            raise DemoError("Sample file names may not contain directories.")
        path = self.root / name
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DemoError(f"Cannot read sample {name}: {exc}") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("analysis"), dict):
            raise DemoError(f"Sample {name} is missing an 'analysis' object.")
        if not payload.get("analyzed_at"):
            raise DemoError(f"Sample {name} is missing 'analyzed_at'.")
        return payload
