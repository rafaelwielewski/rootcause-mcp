import asyncio
import json
import re
from datetime import datetime, UTC
from typing import Any
from urllib.parse import quote

from rootcause_mcp.adapters.aws_cloudwatch.session import extract_aws_error_code, is_aws_auth_error
from rootcause_mcp.common.enums import Severity
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError
from rootcause_mcp.domain.contracts.telemetry_adapter import LogQuery
from rootcause_mcp.domain.entities.evidence import EvidenceRef
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.services.log_template_service import LogTemplateService

LAMBDA_REQUEST_ID_RE = re.compile(
    r'\b(?:RequestId|request_id|aws_request_id)\s*[=:]\s*([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b',
    re.IGNORECASE,
)
XRAY_TRACE_RE = re.compile(r'\bRoot=1-[0-9a-f]{8}-([0-9a-f]{24})\b', re.IGNORECASE)
LAMBDA_TIMEOUT_RE = re.compile(r'Task timed out after \d+(?:\.\d+)? seconds', re.IGNORECASE)
MAX_LOG_PAGES_PER_GROUP = 4


def _escape_filter_term(value: str) -> str:
    return value.replace('\\', '\\\\').replace('"', '\\"')


def _resolve_log_groups(
    query: LogQuery,
    *,
    default_prefix: str,
    default_extra_groups: list[str],
) -> list[str]:
    opts = query.binding_options
    explicit = opts.get('log_groups')
    groups: list[str] = []
    if isinstance(explicit, list):
        groups.extend(str(item).strip() for item in explicit if str(item).strip())
    elif isinstance(opts.get('log_group'), str) and opts['log_group'].strip():
        groups.append(opts['log_group'].strip())
    else:
        selector = query.service_selector.strip()
        if selector.startswith('/'):
            groups.append(selector)
        else:
            prefix = default_prefix.rstrip('/')
            groups.append(f'{prefix}/{selector}')

    access_log_group = opts.get('access_log_group')
    if isinstance(access_log_group, str) and access_log_group.strip():
        groups.append(access_log_group.strip())

    for extra in default_extra_groups:
        if extra and extra not in groups:
            groups.append(extra)

    # Deduplicate preserving order.
    return list(dict.fromkeys(groups))


def _extract_aws_trace_or_request_id(
    message: str,
    structured: dict[str, Any] | None,
    template_service: LogTemplateService,
) -> str | None:
    if structured:
        for key in ('trace_id', 'traceId', 'xray_trace_id', 'requestId', 'request_id', 'aws_request_id', 'extendedRequestId'):
            val = structured.get(key)
            if isinstance(val, str) and val.strip():
                xray_match = XRAY_TRACE_RE.search(val)
                if xray_match:
                    return xray_match.group(1).lower()
                return val.strip().lower()

    otel_trace = template_service.extract_trace_id(message)
    if otel_trace:
        return otel_trace

    xray_match = XRAY_TRACE_RE.search(message)
    if xray_match:
        return xray_match.group(1).lower()

    req_match = LAMBDA_REQUEST_ID_RE.search(message)
    if req_match:
        return req_match.group(1).lower()
    return None


class CloudWatchLogsClient:
    def __init__(
        self,
        *,
        backend_name: str,
        region: str,
        logs_client: Any,
        template_service: LogTemplateService,
        log_group_prefix: str = '/aws/lambda',
        extra_log_groups: list[str] | None = None,
    ) -> None:
        self.__backend_name = backend_name
        self.__region = region
        self.__logs_client = logs_client
        self.__template_service = template_service
        self.__log_group_prefix = log_group_prefix
        self.__extra_log_groups = list(extra_log_groups or [])

    async def check_connectivity(self) -> bool:
        try:
            await asyncio.to_thread(self.__logs_client.describe_log_groups, limit=1)
            return True
        except Exception as exc:
            if is_aws_auth_error(exc):
                raise AdapterAuthenticationError(
                    self.__backend_name,
                    f'CloudWatch Logs authentication/authorization failed: {exc}',
                ) from exc
            return False

    def build_filter_pattern(self, query: LogQuery) -> str | None:
        terms: list[str] = []
        if query.trace_id:
            terms.append(f'"{_escape_filter_term(query.trace_id.strip())}"')
        if query.query_text:
            terms.append(f'"{_escape_filter_term(query.query_text.strip())}"')
        return ' '.join(terms) if terms else None

    async def __query_single_group(
        self,
        *,
        log_group: str,
        query: LogQuery,
        filter_pattern: str | None,
        per_group_limit: int,
    ) -> list[LogEntry]:
        start_ms = int(query.window.start.timestamp() * 1000)
        end_ms = int(query.window.end.timestamp() * 1000)
        collected: list[LogEntry] = []
        next_token: str | None = None

        for _ in range(MAX_LOG_PAGES_PER_GROUP):
            remaining = per_group_limit - len(collected)
            if remaining <= 0:
                break

            kwargs: dict[str, Any] = {
                'logGroupName': log_group,
                'startTime': start_ms,
                'endTime': end_ms,
                'limit': min(remaining, 1000),
            }
            if filter_pattern:
                kwargs['filterPattern'] = filter_pattern
            if next_token:
                kwargs['nextToken'] = next_token

            try:
                response = await asyncio.to_thread(self.__logs_client.filter_log_events, **kwargs)
            except Exception as exc:
                if is_aws_auth_error(exc):
                    raise AdapterAuthenticationError(
                        self.__backend_name,
                        f"CloudWatch Logs access denied for '{log_group}': {exc}",
                    ) from exc
                if extract_aws_error_code(exc) == 'ResourceNotFoundException':
                    return []
                raise AdapterQueryError(
                    self.__backend_name,
                    f"CloudWatch Logs filter_log_events failed on '{log_group}': {exc}",
                ) from exc

            for event in response.get('events') or []:
                if not isinstance(event, dict):
                    continue
                parsed = self.__parse_event(
                    service=query.service,
                    log_group=log_group,
                    event=event,
                    filter_pattern=filter_pattern,
                )
                if query.min_severity is not None and not parsed.severity.meets_threshold(query.min_severity):
                    continue
                collected.append(parsed)
                if len(collected) >= per_group_limit:
                    break

            next_token = response.get('nextToken')
            if not next_token:
                break

        return collected

    async def query_logs(self, query: LogQuery) -> list[LogEntry]:
        log_groups = _resolve_log_groups(
            query,
            default_prefix=self.__log_group_prefix,
            default_extra_groups=self.__extra_log_groups,
        )
        filter_pattern = self.build_filter_pattern(query)
        group_results = await asyncio.gather(
            *(
                self.__query_single_group(
                    log_group=group,
                    query=query,
                    filter_pattern=filter_pattern,
                    per_group_limit=query.limit,
                )
                for group in log_groups
            ),
        )
        entries = [entry for batch in group_results for entry in batch]
        entries.sort(key=lambda item: item.timestamp, reverse=True)
        return entries[: query.limit]

    def __parse_event(
        self,
        *,
        service: str,
        log_group: str,
        event: dict[str, Any],
        filter_pattern: str | None,
    ) -> LogEntry:
        raw_ts_ms = event.get('timestamp')
        timestamp = datetime.fromtimestamp(float(raw_ts_ms) / 1000.0, tz=UTC) if isinstance(raw_ts_ms, int | float) else datetime.now(UTC)
        raw_message = str(event.get('message') or '').strip()
        attributes: dict[str, Any] = {'log_group': log_group}
        if event.get('logStreamName'):
            attributes['log_stream'] = str(event['logStreamName'])

        structured: dict[str, Any] | None = None
        if raw_message.startswith('{') and raw_message.endswith('}'):
            try:
                loaded = json.loads(raw_message)
                if isinstance(loaded, dict):
                    structured = loaded
            except json.JSONDecodeError:
                structured = None

        message, severity = self.__extract_message_and_severity(raw_message, structured, attributes)
        trace_id = _extract_aws_trace_or_request_id(raw_message, structured, self.__template_service)
        template = self.__template_service.normalize_template(message)

        encoded_group = quote(log_group, safe='')
        console_url = (
            f'https://{self.__region}.console.aws.amazon.com/cloudwatch/home'
            f'?region={self.__region}#logsV2:log-groups/log-group/{encoded_group}'
        )
        event_id = str(event['eventId']) if event.get('eventId') else None

        return LogEntry(
            timestamp=timestamp,
            service=service,
            backend=self.__backend_name,
            severity=severity,
            message=message,
            trace_id=trace_id,
            attributes=attributes,
            template=template,
            evidence=EvidenceRef(
                backend=self.__backend_name,
                timestamp=timestamp,
                evidence_id=event_id,
                deep_link=console_url,
                query_hint=f'{log_group} {filter_pattern}'.strip() if filter_pattern else log_group,
            ),
        )

    def __extract_message_and_severity(
        self,
        raw_message: str,
        structured: dict[str, Any] | None,
        attributes: dict[str, Any],
    ) -> tuple[str, Severity]:
        if structured is not None:
            for key, val in structured.items():
                if key not in ('message', 'msg', 'errorMessage') and key not in attributes:
                    attributes[key] = val

            # Handle API Gateway JSON access logs (httpMethod/routeKey + resourcePath/path + status).
            http_status = structured.get('status')
            method = structured.get('httpMethod') or structured.get('method')
            path = structured.get('resourcePath') or structured.get('path') or structured.get('routeKey')
            if http_status is not None and (method or path):
                try:
                    status_int = int(http_status)
                except (TypeError, ValueError):
                    status_int = 200
                latency = structured.get('responseLatency') or structured.get('integrationLatency')
                latency_str = f' ({latency}ms)' if latency is not None else ''
                err_msg = structured.get('integrationErrorMessage') or structured.get('errorMessage')
                err_suffix = f' — {err_msg}' if err_msg else ''
                msg = f'{method or "HTTP"} {path or "/"} -> HTTP {status_int}{latency_str}{err_suffix}'
                if status_int >= 500:
                    sev = Severity.ERROR
                elif status_int == 429 or status_int >= 400:
                    sev = Severity.WARNING
                else:
                    sev = Severity.INFO
                return msg, sev

            # Handle structured Lambda / application JSON logs.
            chosen = ''
            for key in ('message', 'msg', 'errorMessage', 'error', 'detail'):
                candidate = structured.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    chosen = candidate.strip()
                    break
            exc_type = structured.get('errorType')
            if isinstance(exc_type, str) and exc_type and chosen and not chosen.startswith(exc_type):
                chosen = f'{exc_type}: {chosen}'

            raw_level = structured.get('level') or structured.get('severity')
            if isinstance(raw_level, str) and raw_level.strip():
                sev = Severity.from_raw(raw_level, default=Severity.INFO)
            elif exc_type or 'errorMessage' in structured:
                sev = Severity.ERROR
            else:
                sev = self.__template_service.extract_severity(chosen or raw_message, default=Severity.INFO)
            return chosen or raw_message, sev

        # Plain-text Lambda / application logs.
        sev = self.__template_service.extract_severity(raw_message, default=Severity.INFO)
        if sev == Severity.INFO and (
            LAMBDA_TIMEOUT_RE.search(raw_message)
            or 'Traceback (most recent call last)' in raw_message
            or 'UnhandledPromiseRejection' in raw_message
        ):
            sev = Severity.ERROR
        return raw_message or '(empty log event)', sev
