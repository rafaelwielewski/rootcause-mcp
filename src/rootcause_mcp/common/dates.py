import re
from datetime import datetime, timedelta, UTC

from pydantic import BaseModel, ConfigDict, model_validator

from rootcause_mcp.common.errors import InvalidTimeWindowError

RELATIVE_WINDOW_PATTERN = re.compile(
    r'^(?:(?:last|past)\s+)?(?P<amount>\d+)\s*(?P<unit>s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|week|weeks)$',
    re.IGNORECASE,
)

UNIT_MULTIPLIERS: dict[str, timedelta] = {
    's': timedelta(seconds=1),
    'sec': timedelta(seconds=1),
    'secs': timedelta(seconds=1),
    'second': timedelta(seconds=1),
    'seconds': timedelta(seconds=1),
    'm': timedelta(minutes=1),
    'min': timedelta(minutes=1),
    'mins': timedelta(minutes=1),
    'minute': timedelta(minutes=1),
    'minutes': timedelta(minutes=1),
    'h': timedelta(hours=1),
    'hr': timedelta(hours=1),
    'hrs': timedelta(hours=1),
    'hour': timedelta(hours=1),
    'hours': timedelta(hours=1),
    'd': timedelta(days=1),
    'day': timedelta(days=1),
    'days': timedelta(days=1),
    'w': timedelta(weeks=1),
    'week': timedelta(weeks=1),
    'weeks': timedelta(weeks=1),
}


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def parse_timestamp(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return ensure_utc(value)
    cleaned = value.strip()
    if not cleaned:
        raise InvalidTimeWindowError('Timestamp string cannot be empty.')
    if cleaned.endswith('Z') or cleaned.endswith('z'):
        cleaned = f'{cleaned[:-1]}+00:00'
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise InvalidTimeWindowError(f"Invalid ISO-8601 timestamp '{value}'.") from exc
    return ensure_utc(parsed)


class TimeWindow(BaseModel):
    model_config = ConfigDict(frozen=True)

    start: datetime
    end: datetime

    @model_validator(mode='after')
    def _validate_bounds(self) -> 'TimeWindow':
        object.__setattr__(self, 'start', ensure_utc(self.start))
        object.__setattr__(self, 'end', ensure_utc(self.end))
        if self.end <= self.start:
            raise InvalidTimeWindowError(
                f'Time window end ({self.end.isoformat()}) must be strictly after start ({self.start.isoformat()}).',
            )
        return self

    @property
    def duration(self) -> timedelta:
        return self.end - self.start

    @property
    def duration_seconds(self) -> float:
        return self.duration.total_seconds()

    def previous_baseline(self) -> 'TimeWindow':
        span = self.duration
        return TimeWindow(start=self.start - span, end=self.start)


def parse_time_window(
    window: str | None = None,
    start: str | datetime | None = None,
    end: str | datetime | None = None,
    *,
    now: datetime | None = None,
) -> TimeWindow:
    reference_now = ensure_utc(now) if now is not None else datetime.now(tz=UTC)

    if start is not None or end is not None:
        if window is not None:
            raise InvalidTimeWindowError("Specify either 'window' or explicit 'start'/'end', not both.")
        if start is None:
            raise InvalidTimeWindowError("Explicit 'end' requires 'start' to also be provided.")
        parsed_start = parse_timestamp(start)
        parsed_end = parse_timestamp(end) if end is not None else reference_now
        return TimeWindow(start=parsed_start, end=parsed_end)

    expression = (window or '1h').strip().lower()
    if not expression:
        raise InvalidTimeWindowError('Time window expression cannot be empty.')

    today_midnight = reference_now.replace(hour=0, minute=0, second=0, microsecond=0)
    if expression == 'since yesterday':
        return TimeWindow(start=today_midnight - timedelta(days=1), end=reference_now)
    if expression == 'yesterday':
        return TimeWindow(start=today_midnight - timedelta(days=1), end=today_midnight)
    if expression == 'today':
        if reference_now == today_midnight:
            return TimeWindow(start=today_midnight - timedelta(seconds=1), end=reference_now)
        return TimeWindow(start=today_midnight, end=reference_now)

    match = RELATIVE_WINDOW_PATTERN.match(expression)
    if not match:
        raise InvalidTimeWindowError(
            f"Unsupported time window '{window}'. Use '15m', '2h', '1d', 'since yesterday', or ISO-8601 timestamps.",
        )

    amount = int(match.group('amount'))
    if amount <= 0:
        raise InvalidTimeWindowError(f"Time window duration must be positive, got '{window}'.")

    delta = UNIT_MULTIPLIERS[match.group('unit').lower()] * amount
    return TimeWindow(start=reference_now - delta, end=reference_now)
