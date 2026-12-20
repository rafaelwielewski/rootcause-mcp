from datetime import datetime, timedelta, timezone, UTC

import pytest

from rootcause_mcp.common.dates import parse_time_window, parse_timestamp, TimeWindow
from rootcause_mcp.common.errors import InvalidTimeWindowError


def test_should_parse_relative_hours_window_when_given_compact_shorthand() -> None:
    # Given
    now = datetime(2026, 6, 15, 14, 0, 0, tzinfo=UTC)

    # When
    window = parse_time_window(window='2h', now=now)

    # Then
    assert window.start == datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    assert window.end == now
    assert window.duration_seconds == 7200.0


def test_should_parse_natural_language_relative_expressions_when_prefixed_with_last_or_past() -> None:
    # Given
    now = datetime(2026, 6, 15, 14, 0, 0, tzinfo=UTC)

    # When
    last_mins = parse_time_window(window='last 30 minutes', now=now)
    past_days = parse_time_window(window='past 2 days', now=now)
    since_yesterday = parse_time_window(window='since yesterday', now=now)
    yesterday = parse_time_window(window='yesterday', now=now)
    today = parse_time_window(window='today', now=now)

    # Then
    assert last_mins.start == now - timedelta(minutes=30)
    assert past_days.start == now - timedelta(days=2)
    assert since_yesterday.start == datetime(2026, 6, 14, 0, 0, 0, tzinfo=UTC)
    assert yesterday == TimeWindow(
        start=datetime(2026, 6, 14, 0, 0, 0, tzinfo=UTC),
        end=datetime(2026, 6, 15, 0, 0, 0, tzinfo=UTC),
    )
    assert today.start == datetime(2026, 6, 15, 0, 0, 0, tzinfo=UTC)


def test_should_handle_today_window_when_now_is_exact_midnight() -> None:
    # Given
    midnight = datetime(2026, 6, 15, 0, 0, 0, tzinfo=UTC)

    # When
    window = parse_time_window(window='today', now=midnight)

    # Then
    assert window.end == midnight
    assert window.duration_seconds == 1.0


def test_should_parse_explicit_iso_timestamps_and_normalize_to_utc() -> None:
    # Given
    tz_minus_3 = timezone(timedelta(hours=-3))
    start_str = '2026-06-15T09:00:00-03:00'
    end_dt = datetime(2026, 6, 15, 11, 0, 0, tzinfo=tz_minus_3)

    # When
    window = parse_time_window(start=start_str, end=end_dt)
    baseline = window.previous_baseline()

    # Then
    assert window.start == datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    assert window.end == datetime(2026, 6, 15, 14, 0, 0, tzinfo=UTC)
    assert baseline.start == datetime(2026, 6, 15, 10, 0, 0, tzinfo=UTC)
    assert baseline.end == datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)


def test_should_assume_utc_and_default_end_to_now_when_naive_start_is_given() -> None:
    # Given
    now = datetime(2026, 6, 15, 14, 0, 0)
    zulu = '2026-06-15T13:00:00Z'

    # When
    window = parse_time_window(start=zulu, now=now)
    naive_ts = parse_timestamp(datetime(2026, 6, 15, 13, 30, 0))

    # Then
    assert window.start == datetime(2026, 6, 15, 13, 0, 0, tzinfo=UTC)
    assert window.end == datetime(2026, 6, 15, 14, 0, 0, tzinfo=UTC)
    assert naive_ts.tzinfo == UTC


@pytest.mark.parametrize(
    ('kwargs', 'expected_fragment'),
    [
        ({'window': '2h', 'start': '2026-06-15T10:00:00Z'}, 'not both'),
        ({'end': '2026-06-15T10:00:00Z'}, "requires 'start'"),
        ({'window': '   '}, 'cannot be empty'),
        ({'window': '0m'}, 'must be positive'),
        ({'window': 'fortnight'}, 'Unsupported time window'),
        ({'start': ''}, 'cannot be empty'),
        ({'start': 'not-a-date'}, 'Invalid ISO-8601'),
        ({'start': '2026-06-15T14:00:00Z', 'end': '2026-06-15T13:00:00Z'}, 'strictly after start'),
    ],
)
def test_should_raise_invalid_time_window_error_when_inputs_are_malformed(
    kwargs: dict[str, str],
    expected_fragment: str,
) -> None:
    # Given
    now = datetime(2026, 6, 15, 14, 0, 0, tzinfo=UTC)

    # When / Then
    with pytest.raises(InvalidTimeWindowError, match=expected_fragment):
        parse_time_window(now=now, **kwargs)
