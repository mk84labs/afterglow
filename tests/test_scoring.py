from app.scoring import breakeven, classify


def test_classify_copyable_needs_a_30s_edge_outside_fidelity():
    assert classify(8.0, 7.6, 0.48, 88.0) == "COPYABLE"


def test_classify_uncopyable_when_30s_is_negative_or_0s_has_no_edge():
    assert classify(0.8, -2.0, 0.8, 100.0) == "UNCOPYABLE"
    assert classify(-13.7, -15.1, 3.9, 69.0) == "UNCOPYABLE"


def test_classify_marginal_for_thin_band_decay_or_weak_coverage():
    assert classify(5.0, 1.0, 2.0, 90.0) == "MARGINAL"
    assert classify(5.0, 4.0, 0.1, 40.0) == "MARGINAL"
    assert classify(5.0, 2.0, 0.1, 90.0) == "MARGINAL"


def test_classify_insufficient_trades_is_unrated_not_marginal():
    assert classify(None, 2.0, 0.1, 90.0) == "UNRATED"
    assert classify(2.0, None, 0.1, 90.0) == "UNRATED"


def test_breakeven_interpolates_the_first_crossing():
    result = breakeven([1.0, -1.0], [0, 30])
    assert result["kind"] == "dies"
    assert result["seconds"] == 15.0


def test_breakeven_states():
    assert breakeven([0.0, -2.0], [0, 30])["kind"] == "negative_at_zero"
    assert breakeven([1.0, 2.0], [0, 600])["label"] == "Survives >600s"
    assert breakeven([2.0, -1.0, 1.0, -1.0], [0, 30, 60, 600])["seconds"] == 20.0
    # A late revival must not hide the first death.
    revived = breakeven([14.2, -13.7, -36.2, 17.3], [0, 10, 30, 60])
    assert revived["kind"] == "dies"
    assert revived["seconds"] == 5.09
    assert breakeven([None, None], [0, 30])["kind"] == "unknown"
