import hashlib
import re

from rootcause_mcp.common.enums import Severity
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.entities.log_entry import LogEntry

TRACE_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r'\btrace[_-]?id\s*[=:]\s*([0-9a-fA-F]{16,32})\b', re.IGNORECASE),
    re.compile(r'\btrace\s*:\s*([0-9a-fA-F]{8,32})(?:\.{3})?\b', re.IGNORECASE),
    re.compile(r'projects/[^/\s]+/traces/([0-9a-fA-F]{16,32})\b', re.IGNORECASE),
)

LEADING_SEVERITY_PATTERN = re.compile(
    r'^(?:\[\s*)?(?P<level>TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERR|ERROR|SEVERE|CRIT|CRITICAL|FATAL|PANIC)(?:\s*\])?(?:[\s:\-]+)',
    re.IGNORECASE,
)
KEYVAL_SEVERITY_PATTERN = re.compile(
    r'\b(?:level|severity)\s*[=:]\s*"?(?P<level>TRACE|DEBUG|INFO|WARN|WARNING|ERR|ERROR|CRITICAL|FATAL)"?\b',
    re.IGNORECASE,
)
SEMVER_PATTERN = re.compile(r'\b(v\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)\b')
EXCEPTION_TITLE_PATTERN = re.compile(r'\b([A-Z][A-Za-z0-9_]*(?:Error|Exception|Timeout|Failure|Fault))\s*:\s*([^\[\n]{1,120})')

ISO_TS_SUB = re.compile(r'\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b')
UUID_SUB = re.compile(r'\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b')
TRACE_KV_SUB = re.compile(r'(\btrace(?:[_-]?id)?\s*[=:]\s*)[0-9a-fA-F]{8,32}(?:\.{3})?', re.IGNORECASE)
SPAN_KV_SUB = re.compile(r'(\bspan(?:[_-]?id)?\s*[=:]\s*)[0-9a-fA-F]{8,16}', re.IGNORECASE)
LONG_HEX_SUB = re.compile(r'\b[0-9a-fA-F]{16,}\b')
IPV4_SUB = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')
DURATION_SUB = re.compile(r'\b\d+(?:\.\d+)?\s*(?:ms|us|ns|s)\b')
ID_KV_SUB = re.compile(r'(\b[a-zA-Z_]*id\s*[=:]\s*)[0-9A-Za-z_-]+', re.IGNORECASE)
PREFIXED_HEX_ID_SUB = re.compile(r'\b([a-zA-Z]{2,12}[-_])(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{6,16}\b')
LONG_NUMBER_SUB = re.compile(r'\b\d{4,}\b')


class LogTemplateService:
    def extract_trace_id(self, message: str) -> str | None:
        for pattern in TRACE_ID_PATTERNS:
            match = pattern.search(message)
            if match:
                return match.group(1).lower()
        return None

    def extract_severity(self, message: str, default: Severity = Severity.INFO) -> Severity:
        stripped = message.lstrip()
        leading = LEADING_SEVERITY_PATTERN.match(stripped)
        if leading:
            return Severity.from_raw(leading.group('level'), default=default)
        keyval = KEYVAL_SEVERITY_PATTERN.search(stripped)
        if keyval:
            return Severity.from_raw(keyval.group('level'), default=default)
        return default

    def extract_version(self, message: str) -> str | None:
        match = SEMVER_PATTERN.search(message)
        return match.group(1) if match else None

    def extract_headline(self, message: str) -> str:
        non_empty = [line.strip() for line in message.splitlines() if line.strip()]
        if not non_empty:
            return message
        first_line = non_empty[0]
        if first_line.startswith('Traceback (most recent call last):') and len(non_empty) > 1:
            return non_empty[-1]
        return first_line

    def normalize_template(self, message: str) -> str:
        headline = self.extract_headline(message)
        normalized = ISO_TS_SUB.sub('<TS>', headline)
        normalized = TRACE_KV_SUB.sub(r'\1<HEX>', normalized)
        normalized = SPAN_KV_SUB.sub(r'\1<HEX>', normalized)
        normalized = UUID_SUB.sub('<UUID>', normalized)
        normalized = IPV4_SUB.sub('<IP>', normalized)
        normalized = DURATION_SUB.sub('<DURATION>', normalized)
        normalized = ID_KV_SUB.sub(r'\1<ID>', normalized)
        normalized = PREFIXED_HEX_ID_SUB.sub(r'\1<ID>', normalized)
        normalized = LONG_HEX_SUB.sub('<HEX>', normalized)
        normalized = LONG_NUMBER_SUB.sub('<NUM>', normalized)
        return re.sub(r'\s+', ' ', normalized).strip()

    def derive_title(self, template: str) -> str:
        exc_match = EXCEPTION_TITLE_PATTERN.search(template)
        if exc_match:
            exc_name = exc_match.group(1)
            detail = exc_match.group(2).strip().rstrip('.,;-')
            return f'{exc_name}: {detail}'[:120]
        cleaned = LEADING_SEVERITY_PATTERN.sub('', template).strip()
        return (cleaned or template)[:120]

    def compute_fingerprint(self, service: str, template: str) -> str:
        return hashlib.sha256(f'{service}:{template}'.encode()).hexdigest()[:12]

    def group_error_logs(self, logs: list[LogEntry]) -> list[ErrorGroup]:
        buckets: dict[str, dict[str, object]] = {}

        for entry in logs:
            if not entry.severity.meets_threshold(Severity.ERROR):
                continue

            template = entry.template or self.normalize_template(entry.message)
            fingerprint = self.compute_fingerprint(entry.service, template)
            trace_id = entry.trace_id or self.extract_trace_id(entry.message)
            release = (
                str(entry.attributes['service.version'])
                if 'service.version' in entry.attributes
                else (str(entry.attributes['version']) if 'version' in entry.attributes else self.extract_version(entry.message))
            )
            lines = entry.message.splitlines()
            headline = self.extract_headline(entry.message)
            is_traceback = bool(lines) and lines[0].strip().startswith('Traceback (most recent call last):')
            if is_traceback:
                stacktrace: str | None = entry.message
            else:
                stacktrace = '\n'.join(lines[1:]) if len(lines) > 1 else None

            existing = buckets.get(fingerprint)
            if existing is None:
                buckets[fingerprint] = {
                    'fingerprint': fingerprint,
                    'service': entry.service,
                    'backend': entry.backend,
                    'title': self.derive_title(template),
                    'template': template,
                    'count': entry.repeat_count,
                    'first_seen': entry.timestamp,
                    'last_seen': entry.timestamp,
                    'severity': entry.severity,
                    'release': release,
                    'sample_message': headline if lines else entry.message,
                    'sample_stacktrace': stacktrace,
                    'sample_trace_id': trace_id,
                    'sample_trace_ts': entry.timestamp if trace_id else None,
                    'evidence': entry.evidence,
                }
            else:
                existing['count'] = int(existing['count']) + entry.repeat_count  # type: ignore[arg-type]
                if entry.timestamp < existing['first_seen']:  # type: ignore[operator]
                    existing['first_seen'] = entry.timestamp
                if entry.timestamp > existing['last_seen']:  # type: ignore[operator]
                    existing['last_seen'] = entry.timestamp
                if entry.severity.rank > existing['severity'].rank:  # type: ignore[attr-defined]
                    existing['severity'] = entry.severity
                if existing['release'] is None and release is not None:
                    existing['release'] = release
                if trace_id is not None:
                    prev_ts = existing.get('sample_trace_ts')
                    last_seen_ts = existing['last_seen']
                    # Prefer a trace ID at least 3s older than last_seen so async span processors have flushed all services.
                    if existing['sample_trace_id'] is None or (
                        isinstance(prev_ts, type(entry.timestamp))
                        and (last_seen_ts - prev_ts).total_seconds() < 3.0  # type: ignore[operator]
                        and (last_seen_ts - entry.timestamp).total_seconds() >= 3.0  # type: ignore[operator]
                    ):
                        existing['sample_trace_id'] = trace_id
                        existing['sample_trace_ts'] = entry.timestamp
                if existing['sample_stacktrace'] is None and stacktrace is not None:
                    existing['sample_stacktrace'] = stacktrace

        for payload in buckets.values():
            payload.pop('sample_trace_ts', None)
        groups = [ErrorGroup.model_validate(payload) for payload in buckets.values()]
        groups.sort(key=lambda item: (-item.count, -item.last_seen.timestamp()))
        return groups
