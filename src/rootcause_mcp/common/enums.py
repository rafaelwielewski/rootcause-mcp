from enum import StrEnum

SEVERITY_ORDER: dict[str, int] = {
    'debug': 10,
    'info': 20,
    'warning': 30,
    'error': 40,
    'critical': 50,
}

SEVERITY_ALIASES: dict[str, str] = {
    'trace': 'debug',
    'debug': 'debug',
    'dbg': 'debug',
    'info': 'info',
    'information': 'info',
    'notice': 'info',
    'warn': 'warning',
    'warning': 'warning',
    'err': 'error',
    'error': 'error',
    'severe': 'error',
    'crit': 'critical',
    'critical': 'critical',
    'fatal': 'critical',
    'panic': 'critical',
    'emerg': 'critical',
}


class AdapterCapability(StrEnum):
    LOGS = 'logs'
    ERRORS = 'errors'
    METRICS = 'metrics'
    TRACES = 'traces'
    DEPLOYMENTS = 'deployments'
    ALERTS = 'alerts'


class Severity(StrEnum):
    DEBUG = 'debug'
    INFO = 'info'
    WARNING = 'warning'
    ERROR = 'error'
    CRITICAL = 'critical'

    @property
    def rank(self) -> int:
        return SEVERITY_ORDER[self.value]

    def meets_threshold(self, minimum: 'Severity') -> bool:
        return self.rank >= minimum.rank

    @classmethod
    def from_raw(cls, raw: str | None, default: 'Severity | None' = None) -> 'Severity':
        fallback = default if default is not None else cls.INFO
        if not raw:
            return fallback
        normalized = SEVERITY_ALIASES.get(raw.strip().lower())
        if normalized is None:
            return fallback
        return cls(normalized)


class MetricKind(StrEnum):
    REQUEST_RATE = 'request_rate'
    ERROR_RATE = 'error_rate'
    LATENCY_P50 = 'latency_p50'
    LATENCY_P95 = 'latency_p95'
    LATENCY_P99 = 'latency_p99'
    THROTTLES = 'throttles'
    CUSTOM = 'custom'


class HealthStatus(StrEnum):
    HEALTHY = 'healthy'
    DEGRADED = 'degraded'
    CRITICAL = 'critical'
    UNKNOWN = 'unknown'


class AlertState(StrEnum):
    OK = 'ok'
    PENDING = 'pending'
    FIRING = 'firing'


class SpanStatus(StrEnum):
    OK = 'ok'
    ERROR = 'error'
    UNSET = 'unset'
