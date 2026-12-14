"""Heuristic execution guardrails from the curve and current pool depth."""

from __future__ import annotations

import statistics
from typing import Any, Mapping, Sequence

from .paper import fill_reserve_usd
from .scoring import breakeven, classify

D = (0, 10, 30, 60, 300, 600)
MIN_SLIPPAGE_BPS = 10
MAX_SLIPPAGE_BPS = 200
MAX_TRADE_USD = 5000.0
MIN_TRADE_USD = 50.0
LIQUIDITY_FRACTION = 0.01


def _values(results: Sequence[Mapping[str, Any]], cost_pct: float) -> list[float | None]:
    by_delay = {}
    for row in results:
        try:
            by_delay[int(row.get("delay"))] = row.get("total_pct")
        except (TypeError, ValueError):
            continue
    return [
        (float(value) - cost_pct) if value is not None else None for value in
        (by_delay.get(delay) for delay in D)
    ]


def _fills_at(results: Sequence[Mapping[str, Any]], delay: int) -> list[Mapping[str, Any]]:
    chosen = None
    for row in results:
        try:
            current = int(row.get("delay"))
        except (TypeError, ValueError):
            continue
        if chosen is None or abs(current - delay) < abs(int(chosen.get("delay")) - delay):
            chosen = row
    return list((chosen or {}).get("fills") or [])


def compute_guardrails(
    analysis: Mapping[str, Any],
    *,
    cost_pct: float = 0.0,
    copy_delay: int = 30,
    archetype: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    results = [row for row in (analysis.get("results") or []) if isinstance(row, dict)]
    values = _values(results, cost_pct)
    p0, p30 = values[0], values[2]
    be = breakeven(values, D)
    if p0 is None or p0 <= 0:
        max_delay = 0
    elif be["kind"] == "survives":
        max_delay = D[-1]
    elif be["kind"] == "dies":
        max_delay = max(0, int(float(be["seconds"]) * 0.6))
    else:
        max_delay = 0

    fidelity = float((analysis.get("fidelity") or {}).get("median_error_pct") or 0.0)
    trades = analysis.get("trades") or {}
    common = analysis.get("common") or {}
    analyzed = int(trades.get("analyzed") or 0)
    coverage = (int(common.get("trades") or 0) / analyzed * 100.0) if analyzed else 0.0
    stamp = classify(p0, p30, fidelity, coverage)
    edge = min(value for value in (p0, p30) if value is not None) if p0 is not None else 0.0
    allowance = max(0.0, edge - fidelity)
    slippage_bps = int(round(allowance / 2.0 * 100.0))
    slippage_bps = max(MIN_SLIPPAGE_BPS, min(MAX_SLIPPAGE_BPS, slippage_bps))
    max_extra_cost = (
        round(max(0.0, (p30 or 0.0) - fidelity), 2) if stamp == "COPYABLE" else 0.0
    )
    breakeven_s = (
        round(float(be["seconds"]), 1)
        if be["kind"] == "dies" and be["seconds"] is not None
        else 600.0
        if be["kind"] == "survives"
        else 0.0
        if be["kind"] == "negative_at_zero"
        else None
    )

    fills = _fills_at(results, copy_delay)
    measured = [fill_reserve_usd(fill) for fill in fills]
    reserves = [value for value, _ in measured if value > 0]
    direct = sum(1 for _, source in measured if source == "reserve")
    derived = sum(1 for _, source in measured if source == "derived")
    median_reserve = statistics.median(reserves) if reserves else None
    max_trade = None
    if median_reserve:
        raw = min(MAX_TRADE_USD, max(MIN_TRADE_USD, median_reserve * LIQUIDITY_FRACTION))
        max_trade = round(raw / 50.0) * 50.0

    return {
        "wallet": analysis.get("wallet"),
        "stamp": stamp,
        "archetype": (archetype or analysis.get("archetype") or "Unrated"),
        "copy_allowed": stamp == "COPYABLE",
        "max_delay_s": max_delay,
        "max_extra_cost_pct": max_extra_cost,
        "breakeven_s": breakeven_s,
        "breakeven_label": be["label"],
        "coverage_pct": round(coverage, 2),
        "analyzed_at": analysis.get("analyzed_at"),
        "cost_pct": cost_pct,
        "copy_delay_s": copy_delay,
        "max_slippage_bps": slippage_bps,
        "max_trade_size_usd": max_trade,
        "liquidity": {
            "fills_total": len(fills),
            "fills_with_reserve": len(reserves),
            "reserves_direct": direct,
            "reserves_derived": derived,
            "median_reserve_usd": round(median_reserve, 2) if median_reserve else None,
        },
        "note": (
            "Heuristic caps from the replayed curve and current pool depth. "
            "Exit impact is not replayed; not financial advice."
        ),
    }
