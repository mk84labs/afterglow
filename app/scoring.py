"""Deterministic verdict stamps and breakeven delay.

The same rules run in the browser (web/app.js) so the stamp, the ladder and the
share card agree with the API. Keep the two implementations in step.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

COPYABLE = "COPYABLE"
MARGINAL = "MARGINAL"
UNCOPYABLE = "UNCOPYABLE"
UNRATED = "UNRATED"


def classify(
    p0: float | None,
    p30: float | None,
    fidelity: float | None = None,
    coverage: float = 100.0,
) -> str:
    """One of COPYABLE / MARGINAL / UNCOPYABLE.

    UNCOPYABLE: no edge at 0s, or the 30s copy is not profitable.
    MARGINAL: thin 30s edge (inside fidelity), weak coverage, or half the edge
    already gone by 30s.
    COPYABLE: positive at 30s, outside fidelity, with solid coverage.
    """
    if p0 is None or p30 is None:
        return UNRATED
    band = float(fidelity or 0.0)
    if p0 <= 0 or p30 <= 0:
        return UNCOPYABLE
    if abs(p30) <= band + 0.05:
        return MARGINAL
    if coverage < 60.0:
        return MARGINAL
    if p30 < p0 * 0.5:
        return MARGINAL
    return COPYABLE


def breakeven(
    values: Sequence[float | None], delays: Sequence[int]
) -> dict[str, object]:
    """First crossing below zero on the (cost-adjusted) curve.

    Returns ``seconds`` (float or None), ``kind`` in
    ``negative_at_zero | dies | survives | unknown`` and a display label.
    """
    points = [
        (int(delay), float(value))
        for delay, value in zip(delays, values)
        if value is not None
    ]
    points.sort()
    if not points:
        return {"seconds": None, "kind": "unknown", "label": "—"}
    if points[0][1] <= 0:
        return {"seconds": None, "kind": "negative_at_zero", "label": "Negative at 0s"}
    for (t0, v0), (t1, v1) in zip(points, points[1:]):
        if v1 <= 0 < v0:
            span = v0 - v1
            seconds = t0 + (v0 / span) * (t1 - t0) if span else float(t0)
            return {
                "seconds": round(seconds, 2),
                "kind": "dies",
                "label": f"Edge dies at {format_seconds(seconds)}",
            }
    if all(value > 0 for _, value in points):
        last_t = points[-1][0]
        return {
            "seconds": None,
            "kind": "survives",
            "label": f"Survives >{last_t}s",
        }
    return {"seconds": None, "kind": "unknown", "label": "—"}


def format_seconds(seconds: float) -> str:
    if seconds < 10:
        text = f"{seconds:.1f}".rstrip("0").rstrip(".")
        return f"{text}s"
    if seconds < 60:
        return f"{round(seconds)}s"
    minutes, rest = divmod(round(seconds), 60)
    if rest:
        return f"{minutes}m {rest}s"
    return f"{minutes}m"


# --------------------------------------------------------------- archetypes

MEV_SNIPER = "MEV_SNIPER"
MOMENTUM_SCALPER = "MOMENTUM_SCALPER"
CONVICTION_SWING = "CONVICTION_SWING"
NEGATIVE_EDGE = "NEGATIVE_EDGE"
UNKNOWN = "UNKNOWN"

ARCHETYPE_LABELS = {
    MEV_SNIPER: "MEV / Sniper",
    MOMENTUM_SCALPER: "Momentum Scalper",
    CONVICTION_SWING: "Conviction Swing",
    NEGATIVE_EDGE: "Negative Edge",
    UNKNOWN: "Unrated",
}

PLOT_DELAYS = (0, 10, 30, 60, 300, 600)


def _pct(results: Sequence[Mapping[str, Any]], delay: int) -> float | None:
    for row in results:
        try:
            current = int(row.get("delay"))
        except (TypeError, ValueError):
            continue
        if current == delay:
            value = row.get("total_pct")
            return float(value) if value is not None else None
    return None


def _trades_per_hour(analysis: Mapping[str, Any]) -> float:
    bot = analysis.get("bot") or {}
    reported = bot.get("trades_per_hour")
    if reported is not None:
        return float(reported)
    trades = analysis.get("trades") or {}
    first = trades.get("first_ts")
    last = trades.get("last_ts")
    count = int(trades.get("analyzed") or 0)
    if first is None or last is None or last <= first or count <= 0:
        return 0.0
    return count / ((float(last) - float(first)) / 3600.0)


def classify_analysis(analysis: Mapping[str, Any]) -> dict[str, Any]:
    """One deterministic archetype from the replayed curve.

    Negative Edge wins first; then a surviving 30s-600s edge is a Conviction
    Swing; a short half-life or a collapse by 30s is a MEV / Sniper; the rest
    are Momentum Scalpers.
    """
    results = [row for row in (analysis.get("results") or []) if isinstance(row, dict)]
    p0 = _pct(results, 0)
    p30 = _pct(results, 30)
    p600 = _pct(results, 600)
    half_life = analysis.get("half_life_s")
    if half_life is None:
        half_life = analysis.get("half_life_robust_s")
    fidelity = (analysis.get("fidelity") or {}).get("median_error_pct")
    bot = analysis.get("bot") or {}
    bot_like = bool(bot.get("is_bot_like"))
    cadence = _trades_per_hour(analysis)
    values = [
        _pct(results, delay) for delay in PLOT_DELAYS
    ]
    be = breakeven(
        [value - 0.0 if value is not None else None for value in values], PLOT_DELAYS
    )
    decay = (p0 - p30) / p0 if p0 is not None and p30 is not None and p0 > 0 else None
    inputs = {
        "return_0s_pct": p0,
        "return_30s_pct": p30,
        "return_600s_pct": p600,
        "half_life_s": half_life,
        "breakeven": be,
        "decay_ratio": round(decay, 4) if decay is not None else None,
        "trades_per_hour": round(cadence, 2),
        "bot_like": bot_like,
        "fidelity_pct": fidelity,
    }

    if p0 is None:
        return _archetype(UNKNOWN, "Not enough priced trades to classify.", inputs)
    if p0 <= 0:
        return _archetype(
            NEGATIVE_EDGE,
            f"Negative at 0s ({p0:+.2f}%); copying it loses from the start.",
            inputs,
        )

    survives = p30 is not None and p30 > 0 and p600 is not None and p600 > 0
    if (
        survives
        and (half_life is None or half_life > 60)
        and (decay is None or decay <= 0.5)
        and (be["kind"] == "survives" or (be["seconds"] or 0) >= 60)
    ):
        reason = f"30s {p30:+.1f}% and 600s {p600:+.1f}%; the edge survives the delay."
        return _archetype(CONVICTION_SWING, reason, inputs)

    if (
        (half_life is not None and half_life <= 60)
        or (p30 is not None and p30 <= 0)
        or (decay is not None and decay >= 0.6)
        or (bot_like and decay is not None and decay >= 0.3)
    ):
        if half_life is not None and half_life <= 60:
            reason = f"Half-life {half_life:.1f}s; the 0s edge collapses almost immediately."
        elif decay is not None:
            reason = f"{decay * 100:.0f}% of the 0s edge is gone by 30s."
        else:
            reason = "Rapid collapse after 0s."
        return _archetype(MEV_SNIPER, reason, inputs)

    reason = (
        f"Positive at 0s ({p0:+.1f}%) but decays by 30s"
        + (f" to {p30:+.1f}%." if p30 is not None else ".")
    )
    return _archetype(MOMENTUM_SCALPER, reason, inputs)


def _archetype(key: str, reason: str, inputs: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": key,
        "label": ARCHETYPE_LABELS[key],
        "reason": reason,
        "inputs": inputs,
    }


def archetype_fields(analysis: Mapping[str, Any]) -> dict[str, Any]:
    """Flat fields stored on API payloads, summaries and scan rows."""
    result = classify_analysis(analysis)
    return {
        "archetype": result["label"],
        "archetype_key": result["key"],
        "archetype_reason": result["reason"],
    }
