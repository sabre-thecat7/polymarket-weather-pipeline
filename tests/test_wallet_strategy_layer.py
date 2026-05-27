import sqlite3

import pytest

from wallet_analytics.strategy_layer import (
    CandidateKey,
    WalletStrategyStore,
    ensure_wallet_strategy_schema,
    lead_label,
)


def _seed(conn: sqlite3.Connection) -> None:
    ensure_wallet_strategy_schema(conn)
    conn.executemany(
        """
        INSERT INTO wallet_pattern_results
        (city, side, lead_label, price_band, bucket_shape, source_quality,
         sample_count, gross_profit, gross_loss, pnl, avoid_count, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                "Toronto",
                "NO",
                "D-0",
                "expensive",
                "exact_bucket",
                "fresh",
                24,
                90,
                40,
                50,
                0,
                "2026-05-27T00:00:00+00:00",
            ),
            (
                "Toronto",
                "YES",
                "D-0",
                "lotto",
                "upper_tail_threshold",
                "fresh",
                8,
                0,
                0,
                0,
                0,
                "2026-05-27T00:00:00+00:00",
            ),
            (
                "London",
                "YES",
                "D-0",
                "lotto",
                "exact_bucket",
                "fresh",
                20,
                10,
                80,
                -70,
                4,
                "2026-05-27T00:00:00+00:00",
            ),
        ],
    )
    conn.commit()


def _candidate(
    *,
    city: str,
    side: str,
    bucket: str,
    price: float,
    edge: float,
    lead_hours: int | float | None,
    observed_max_source: str,
    observed_max_age_min: float,
) -> CandidateKey:
    return CandidateKey(
        city=city,
        side=side,
        bucket=bucket,
        price=price,
        edge=edge,
        lead_hours=lead_hours,
        local_hour=13,
        hours_to_peak=2.0,
        observed_max_source=observed_max_source,
        observed_max_age_min=observed_max_age_min,
    )


@pytest.fixture
def seeded_conn():
    conn = sqlite3.connect(":memory:")
    try:
        _seed(conn)
        yield conn
    finally:
        conn.close()


def test_strategy_store_labels_strong_pattern(seeded_conn):
    store = WalletStrategyStore(seeded_conn)

    decision = store.classify(
        _candidate(
            city="Toronto",
            side="NO",
            bucket="27°C",
            price=0.78,
            edge=-0.16,
            lead_hours=0,
            observed_max_source="metar",
            observed_max_age_min=10,
        )
    )

    assert decision.label == "wallet_pattern_strong"
    assert decision.sample_count == 24
    assert decision.historical_pf == 2.25


def test_strategy_store_labels_unknown_when_sample_is_small(seeded_conn):
    store = WalletStrategyStore(seeded_conn)

    decision = store.classify(
        _candidate(
            city="Toronto",
            side="YES",
            bucket="≥30°C",
            price=0.04,
            edge=0.18,
            lead_hours=0,
            observed_max_source="iem_asos",
            observed_max_age_min=6,
        )
    )

    assert decision.label == "wallet_pattern_unknown"
    assert decision.sample_count == 8


def test_strategy_store_labels_avoid_when_bad_pattern_repeats(seeded_conn):
    store = WalletStrategyStore(seeded_conn)

    decision = store.classify(
        _candidate(
            city="London",
            side="YES",
            bucket="13°C",
            price=0.06,
            edge=0.17,
            lead_hours=0,
            observed_max_source="metar",
            observed_max_age_min=7,
        )
    )

    assert decision.label == "wallet_pattern_avoid"
    assert decision.sample_count == 20


def test_strategy_store_labels_unknown_when_no_row_matches(seeded_conn):
    store = WalletStrategyStore(seeded_conn)

    decision = store.classify(
        _candidate(
            city="Chicago",
            side="NO",
            bucket="27°C",
            price=0.78,
            edge=-0.16,
            lead_hours=0,
            observed_max_source="metar",
            observed_max_age_min=10,
        )
    )

    assert decision.label == "wallet_pattern_unknown"
    assert decision.sample_count == 0
    assert decision.historical_pf is None


def test_strategy_store_normalizes_city_and_stored_side(seeded_conn):
    seeded_conn.execute(
        """
        INSERT INTO wallet_pattern_results
        (city, side, lead_label, price_band, bucket_shape, source_quality,
         sample_count, gross_profit, gross_loss, pnl, avoid_count, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "chicago ",
            " no ",
            "D-0",
            "expensive",
            "exact_bucket",
            "fresh",
            24,
            90,
            40,
            50,
            0,
            "2026-05-27T00:00:00+00:00",
        ),
    )
    seeded_conn.commit()
    store = WalletStrategyStore(seeded_conn)

    decision = store.classify(
        _candidate(
            city="Chicago",
            side="no",
            bucket="27°C",
            price=0.78,
            edge=-0.16,
            lead_hours=0,
            observed_max_source="metar",
            observed_max_age_min=10,
        )
    )

    assert decision.label == "wallet_pattern_strong"
    assert decision.sample_count == 24


def test_strategy_store_keeps_zero_loss_profitable_pattern_unknown(seeded_conn):
    seeded_conn.execute(
        """
        INSERT INTO wallet_pattern_results
        (city, side, lead_label, price_band, bucket_shape, source_quality,
         sample_count, gross_profit, gross_loss, pnl, avoid_count, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "Paris",
            "NO",
            "D-0",
            "expensive",
            "exact_bucket",
            "fresh",
            24,
            90,
            0,
            90,
            0,
            "2026-05-27T00:00:00+00:00",
        ),
    )
    seeded_conn.commit()
    store = WalletStrategyStore(seeded_conn)

    decision = store.classify(
        _candidate(
            city="Paris",
            side="NO",
            bucket="27°C",
            price=0.78,
            edge=-0.16,
            lead_hours=0,
            observed_max_source="metar",
            observed_max_age_min=10,
        )
    )

    assert decision.label == "wallet_pattern_neutral"
    assert decision.historical_pf is None


def test_strategy_store_does_not_mutate_connection_row_factory(seeded_conn):
    original_row_factory = seeded_conn.row_factory
    store = WalletStrategyStore(seeded_conn)

    store.classify(
        _candidate(
            city="Toronto",
            side="NO",
            bucket="27°C",
            price=0.78,
            edge=-0.16,
            lead_hours=0,
            observed_max_source="metar",
            observed_max_age_min=10,
        )
    )

    assert seeded_conn.row_factory is original_row_factory


@pytest.mark.parametrize(
    ("lead_hours", "expected"),
    [
        (None, "unknown"),
        (0, "D-0"),
        (11.99, "D-0"),
        (12, "D-1"),
        (35.99, "D-1"),
        (36, "D-2"),
        (59.99, "D-2"),
        (60, "D-3+"),
    ],
)
def test_lead_label_maps_hour_ranges(lead_hours, expected):
    assert lead_label(lead_hours) == expected
