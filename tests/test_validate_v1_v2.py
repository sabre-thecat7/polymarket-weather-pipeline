from scripts import validate_v1_v2


def test_signal_match_is_hard_gate_by_default():
    passed, verdict, match_rate = validate_v1_v2.signal_match_verdict(
        total_v1=100,
        total_v2=500,
        total_matched=79,
    )

    assert passed is False
    assert match_rate == 79.0
    assert verdict.startswith("FAIL")


def test_signal_match_diagnostic_mode_is_non_passing_by_default():
    passed, verdict, match_rate = validate_v1_v2.signal_match_verdict(
        total_v1=100,
        total_v2=500,
        total_matched=79,
        legacy_parity_gate=False,
    )

    assert passed is False
    assert match_rate == 79.0
    assert verdict.startswith("DIAGNOSTIC")


def test_signal_match_legacy_gate_passes_at_original_threshold():
    passed, verdict, match_rate = validate_v1_v2.signal_match_verdict(
        total_v1=100,
        total_v2=500,
        total_matched=80,
        legacy_parity_gate=True,
    )

    assert passed is True
    assert match_rate == 80.0
    assert verdict.startswith("PASS")


def test_count_redis_keys_uses_bounded_scan_iterations():
    class FakeRedis:
        def __init__(self):
            self.calls = []

        def scan(self, cursor, *, match, count):
            self.calls.append((cursor, match, count))
            next_cursor = cursor + 1
            keys = [f"key:{cursor}:{index}" for index in range(count)]
            return next_cursor, keys

    fake = FakeRedis()

    count, truncated = validate_v1_v2._count_redis_keys(fake, "pm:prices:*")

    assert count == validate_v1_v2.REDIS_SCAN_LIMIT
    assert truncated is True
    assert len(fake.calls) == validate_v1_v2.REDIS_SCAN_LIMIT // validate_v1_v2.REDIS_SCAN_COUNT
    assert fake.calls[0] == (0, "pm:prices:*", validate_v1_v2.REDIS_SCAN_COUNT)


def test_count_redis_keys_stops_after_max_iterations_even_with_no_matches():
    class FakeRedis:
        def __init__(self):
            self.calls = []

        def scan(self, cursor, *, match, count):
            self.calls.append((cursor, match, count))
            return cursor + 1, []

    fake = FakeRedis()

    count, truncated = validate_v1_v2._count_redis_keys(fake, "pm:prices:*")

    assert count == 0
    assert truncated is True
    assert len(fake.calls) == validate_v1_v2.REDIS_SCAN_MAX_ITERATIONS


def test_diagnostic_zero_exit_does_not_change_status_to_pass():
    assert validate_v1_v2._exit_success("DIAGNOSTIC", allow_diagnostic_zero_exit=False) is False
    assert validate_v1_v2._exit_success("DIAGNOSTIC", allow_diagnostic_zero_exit=True) is True
    assert validate_v1_v2._exit_success("PASS", allow_diagnostic_zero_exit=False) is True
