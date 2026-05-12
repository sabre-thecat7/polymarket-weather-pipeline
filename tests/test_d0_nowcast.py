from wallet_analytics.d0_nowcast import (
    classify_candidate,
    contract_wins,
    d0_price_band,
    parse_bucket_bounds,
    score_candidate,
    settlement_result,
)


def test_parse_threshold_and_range_buckets():
    upper = parse_bucket_bounds(">=66", city="Austin")
    lower = parse_bucket_bounds("<=69", city="NYC")
    exact = parse_bucket_bounds("24C", city="London")
    range_bucket = parse_bucket_bounds("64-65", city="NYC")

    assert upper.shape == "upper_tail_threshold"
    assert upper.lo == 66
    assert upper.hi == float("inf")
    assert lower.shape == "lower_tail_threshold"
    assert lower.lo == float("-inf")
    assert lower.hi == 69
    assert exact.shape == "exact_bucket"
    assert exact.lo == 24
    assert exact.hi == 24
    assert range_bucket.shape == "range_bucket"
    assert range_bucket.lo == 64
    assert range_bucket.hi == 65


def test_parse_unicode_thresholds_and_degree_units():
    upper = parse_bucket_bounds("≥66°F", city="Austin")
    lower = parse_bucket_bounds("≤ 69 °F", city="NYC")
    range_bucket = parse_bucket_bounds("64°F - 65°F", city="NYC")

    assert upper.shape == "upper_tail_threshold"
    assert upper.lo == 66
    assert lower.shape == "lower_tail_threshold"
    assert lower.hi == 69
    assert range_bucket.shape == "range_bucket"
    assert range_bucket.lo == 64
    assert range_bucket.hi == 65


def test_contract_wins_respects_side_and_bucket_shape():
    upper = parse_bucket_bounds(">=66", city="Austin")
    dead_range = parse_bucket_bounds("64-65", city="NYC")

    assert contract_wins(67, "YES", upper) is True
    assert contract_wins(64, "YES", upper) is False
    assert contract_wins(66, "NO", dead_range) is True
    assert contract_wins(65, "NO", dead_range) is False


def test_settlement_result_uses_binary_profit_math():
    bucket = parse_bucket_bounds("64-65", city="NYC")

    win = settlement_result(entry_price=0.97, shares=100, side="NO", bounds=bucket, final_max=66)
    loss = settlement_result(entry_price=0.97, shares=100, side="NO", bounds=bucket, final_max=65)

    assert win.win is True
    assert win.gross_profit == 3.0
    assert win.gross_loss == 0.0
    assert win.net_pnl == 3.0
    assert loss.win is False
    assert loss.gross_profit == 0.0
    assert loss.gross_loss == 97.0
    assert loss.net_pnl == -97.0


def test_price_bands_match_d0_replay_cutoffs():
    assert d0_price_band(0.84) == "<85c"
    assert d0_price_band(0.95) == "95-98c"
    assert d0_price_band(0.985) == "98-99c"
    assert d0_price_band(0.995) == "99c+"


def test_classify_candidate_is_weather_first():
    dead = parse_bucket_bounds("64-65", city="NYC")
    upper = parse_bucket_bounds(">=66", city="Austin")

    assert (
        classify_candidate("NO", dead, observed_running_max=66, remaining_cross_prob=0.0)
        == "d0_dead_bucket_no"
    )
    assert (
        classify_candidate("YES", upper, observed_running_max=66, remaining_cross_prob=0.0)
        == "d0_tail_threshold_lock"
    )
    assert (
        classify_candidate("YES", upper, observed_running_max=64, remaining_cross_prob=0.72)
        == "d0_nowcast_tail"
    )
    assert (
        classify_candidate("YES", dead, observed_running_max=65, remaining_cross_prob=0.0)
        == "out_of_scope"
    )


def test_score_candidate_does_not_require_wallet_participation():
    bounds = parse_bucket_bounds("64-65", city="NYC")

    score = score_candidate(
        city="NYC",
        market_date="2026-05-02",
        bucket="64-65",
        side="NO",
        bounds=bounds,
        observed_running_max=66,
        observed_max_source="metar",
        observed_max_age_min=20,
        remaining_cross_prob=0.0,
        entry_price=0.97,
        replay_ts="2026-05-02T15:30:00+00:00",
        wallet_participation="absent",
    )

    assert score.candidate_class == "d0_dead_bucket_no"
    assert score.strategy_variant == "running_max_only"
    assert score.price_band == "95-98c"
    assert score.market_yield == 0.03
    assert score.wallet_participation == "absent"
    assert score.decision_label == "late/chase"


def test_score_candidate_flags_stale_observation_and_tail_loss():
    bounds = parse_bucket_bounds(">=66", city="Austin")

    score = score_candidate(
        city="Austin",
        market_date="2026-05-04",
        bucket=">=66",
        side="YES",
        bounds=bounds,
        observed_running_max=64,
        observed_max_source="open_meteo_proxy",
        observed_max_age_min=130,
        remaining_cross_prob=0.72,
        entry_price=0.99,
        replay_ts="2026-05-04T19:30:00+00:00",
        wallet_participation="late_confirmation",
    )

    assert score.candidate_class == "d0_nowcast_tail"
    assert score.source_confidence == "downgraded"
    assert score.tail_loss_flag is True
    assert score.decision_label == "skip"


def test_score_candidate_downgrades_unknown_fresh_weather_source():
    bounds = parse_bucket_bounds("64-65", city="NYC")

    score = score_candidate(
        city="NYC",
        market_date="2026-05-02",
        bucket="64-65",
        side="NO",
        bounds=bounds,
        observed_running_max=66,
        observed_max_source="mystery_feed",
        observed_max_age_min=5,
        remaining_cross_prob=0.0,
        entry_price=0.97,
        replay_ts="2026-05-02T15:30:00+00:00",
    )

    assert score.source_confidence == "downgraded"
    assert score.decision_label == "skip"


def test_score_candidate_trusts_station_collector_source_aliases():
    bounds = parse_bucket_bounds("64-65", city="NYC")

    for source in ("iem", "nws", "iem_asos", "nws_latest"):
        score = score_candidate(
            city="NYC",
            market_date="2026-05-02",
            bucket="64-65",
            side="NO",
            bounds=bounds,
            observed_running_max=66,
            observed_max_source=source,
            observed_max_age_min=20,
            remaining_cross_prob=0.0,
            entry_price=0.91,
            replay_ts="2026-05-02T15:30:00+00:00",
        )

        assert score.source_confidence == "ready"
        assert score.decision_label == "pre-lock candidate"


def test_score_candidate_emits_normalized_side_and_classifies_correctly():
    bounds = parse_bucket_bounds("64-65", city="NYC")

    score = score_candidate(
        city="NYC",
        market_date="2026-05-02",
        bucket="64-65",
        side="no",
        bounds=bounds,
        observed_running_max=66,
        observed_max_source="metar",
        observed_max_age_min=20,
        remaining_cross_prob=0.0,
        entry_price=0.97,
        replay_ts="2026-05-02T15:30:00+00:00",
    )

    assert score.side == "NO"
    assert score.candidate_class == "d0_dead_bucket_no"
