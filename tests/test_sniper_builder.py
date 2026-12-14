"""Sniper builder guards for replays with no priced 0s result."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from build_sniper_sample import (  # noqa: E402
    choose_sniper,
    fmt_pct,
    sniper_counts_ok,
    zero_is_usable,
)
from build_samples import summary_metrics  # noqa: E402


def row(delay: int, *, priced: int = 1, pct: float | None = 10.0, unpriced: int = 0):
    return SimpleNamespace(
        delay=delay,
        trades_priced=priced,
        unpriced=unpriced,
        total_pct=pct,
        total_usd=(pct or 0.0),
    )


def analysis(*rows):
    return SimpleNamespace(results=list(rows), trades_analyzed=4)


def test_no_delay_zero_is_rejected():
    usable, reason = zero_is_usable(analysis(row(1)))
    assert usable is False
    assert "delay-0" in reason


def test_zero_with_no_priced_fill_is_rejected():
    usable, reason = zero_is_usable(analysis(row(0, priced=0, pct=None, unpriced=4)))
    assert usable is False
    assert "priced" in reason


def test_zero_without_a_return_is_rejected():
    usable, reason = zero_is_usable(analysis(row(0, pct=None)))
    assert usable is False
    assert "unavailable" in reason


def pick(order: int, priced0: int, run_up: float, priced30: int = 4):
    return {
        "order": order,
        "priced0": priced0,
        "priced30": priced30,
        "run_up": run_up,
        "wallet": f"w{order}",
    }


def test_sniper_count_thresholds():
    assert sniper_counts_ok(6, 4) is True
    assert sniper_counts_ok(5, 4) is False
    assert sniper_counts_ok(6, 3) is False


def test_choose_sniper_prefers_evidence_over_drama():
    # the second candidate has the larger run-up but fewer priced 0s fills
    picks = [pick(1, 12, 0.4), pick(2, 7, 3.0)]
    assert choose_sniper(picks)["order"] == 1


def test_choose_sniper_tie_breaks_on_run_up():
    picks = [pick(1, 8, 0.5), pick(2, 8, 1.5)]
    assert choose_sniper(picks)["order"] == 2
    assert choose_sniper([]) is None


def test_summary_metrics_for_the_first_screen():
    analysis = SimpleNamespace(
        results_full=[
            row(0, pct=0.81),
            row(30, pct=-1.98),
            row(600, pct=-3.15),
        ],
        fidelity={"median_error_pct": 0.80},
    )
    metrics = summary_metrics(analysis)
    assert metrics == {
        "return_0s_pct": 0.81,
        "return_30s_pct": -1.98,
        "return_600s_pct": -3.15,
        "fidelity_pct": 0.80,
    }

    sparse = SimpleNamespace(results_full=[row(0, pct=None)], fidelity={})
    assert summary_metrics(sparse) == {
        "return_0s_pct": None,
        "return_30s_pct": None,
        "return_600s_pct": None,
        "fidelity_pct": None,
    }


def test_priced_zero_is_accepted_and_formats_safely():
    usable, reason = zero_is_usable(analysis(row(0, pct=12.345)))
    assert usable is True
    assert reason == ""
    assert fmt_pct(row(0, pct=12.345)) == "12.35%"
    assert fmt_pct(row(0, pct=None)) == "n/a"
    assert fmt_pct(None) == "n/a"
