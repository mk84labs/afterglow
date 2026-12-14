"""Liquidity helpers shared by guardrails and the paper simulator.

Fills from new analyses carry the pool's side reserve. Older bundled samples
predate that field, so the reserve is reconstructed from the fill's own
replayed impact (``impact = size / reserve`` on a buy). Both paths are real
measurements from the replay, not invented depth.
"""

from __future__ import annotations

from typing import Any, Mapping

MAX_IMPACT = 0.10  # 10%: beyond this the constant-product estimate is fiction


def fill_reserve_usd(fill: Mapping[str, Any]) -> tuple[float, str]:
    """Return (side reserve USD, source). Source is reserve|derived|unavailable."""
    direct = float(fill.get("reserve_usd") or 0.0)
    if direct > 0:
        return direct, "reserve"
    impact = float(fill.get("impact") or 0.0)
    size = float(fill.get("size_usd") or 0.0)
    if impact <= 0 or size <= 0:
        return 0.0, "unavailable"
    if fill.get("side") == "sell":
        # sell impact = Δ / (reserve + Δ)
        reserve = size / impact - size
    else:
        reserve = size / impact
    if reserve <= 0:
        return 0.0, "unavailable"
    return reserve, "derived"


def copy_impact(size_usd: float, reserve_usd: float) -> float:
    """The requested approximation, capped at MAX_IMPACT."""
    if size_usd <= 0 or reserve_usd <= 0:
        return 0.0
    return min(MAX_IMPACT, size_usd / (2.0 * reserve_usd))
