from app.scoring import archetype_fields, classify_analysis


def analysis(
    p0,
    p30,
    p600=None,
    *,
    half_life=None,
    bot_like=False,
    cadence=2.0,
):
    return {
        "results": [
            {"delay": 0, "total_pct": p0},
            {"delay": 10, "total_pct": p30},
            {"delay": 30, "total_pct": p30},
            {"delay": 60, "total_pct": p30},
            {"delay": 300, "total_pct": p600},
            {"delay": 600, "total_pct": p600},
        ],
        "half_life_s": half_life,
        "bot": {"is_bot_like": bot_like, "trades_per_hour": cadence},
        "trades": {"analyzed": 10, "first_ts": 0, "last_ts": 3600},
    }


def test_negative_at_zero_is_negative_edge():
    result = classify_analysis(analysis(-1.2, -1.1, -1.2))
    assert result["key"] == "NEGATIVE_EDGE"
    assert result["label"] == "Negative Edge"


def test_short_half_life_is_a_sniper():
    result = classify_analysis(analysis(14.2, -36.2, None, half_life=2.06))
    assert result["key"] == "MEV_SNIPER"
    assert "Half-life" in result["reason"]


def test_surviving_edge_is_conviction():
    result = classify_analysis(analysis(8.0, 7.6, 7.2))
    assert result["key"] == "CONVICTION_SWING"
    assert result["label"] == "Conviction Swing"


def test_positive_but_decaying_past_600_is_momentum():
    result = classify_analysis(analysis(10.0, 6.0, -1.0, half_life=120))
    assert result["key"] == "MOMENTUM_SCALPER"


def test_bot_cadence_with_moderate_decay_is_a_sniper():
    result = classify_analysis(
        analysis(10.0, 6.5, -1.0, half_life=120, bot_like=True, cadence=30)
    )
    assert result["key"] == "MEV_SNIPER"


def test_payload_fields_are_flat_strings():
    fields = archetype_fields(analysis(8.0, 7.6, 7.2))
    assert fields["archetype"] == "Conviction Swing"
    assert fields["archetype_key"] == "CONVICTION_SWING"
    assert fields["archetype_reason"]
