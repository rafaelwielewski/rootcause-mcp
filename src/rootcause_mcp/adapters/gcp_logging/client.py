import json
from datetime import datetime, UTC
from typing import Any
from urllib.parse import quote

import httpx

from rootcause_mcp.adapters.gcp_logging.auth import TokenProvider
from rootcause_mcp.common.dates import parse_timestamp
from rootcause_mcp.common.enums import Severity
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError
from rootcause_mcp.domain.contracts.telemetry_adapter import LogQuery
from rootcause_mcp.domain.entities.evidence import EvidenceRef
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.services.log_template_service import LogTemplateService

DEFAULT_SERVICE_LABEL_BY_RESOURCE: dict[str, str] = {
    'gae_app': 'module_id',
    'cloud_run_revision': 'service_name',
    'k8s_container': 'container_name',
    'cloud_function': 'function_name',
}

SEVERITY_TO_GCP: dict[Severity, str] = {
    Severity.DEBUG: 'DEBUG',
    Severity.INFO: 'INFO',
    Severity.WARNING: 'WARNING',
    Severity.ERROR: 'ERROR',
    Severity.CRITICAL: 'CRITICAL',
}

GCP_TO_SEVERITY: dict[str, Severity] = {
    'DEFAULT': Severity.INFO,
    'DEBUG': Severity.DEBUG,
    'INFO': Severity.INFO,
    'NOTICE': Severity.INFO,
    'WARNING': Severity.WARNING,
    'ERROR': Severity.ERROR,
    'CRITICAL': Severity.CRITICAL,
    'ALERT': Severity.CRITICAL,
    'EMERGENCY': Severity.CRITICAL,
}

MAX_PAGINATION_PAGES = 5


def _escape_gcp_literal(value: str) -> str:
    return value.replace('\\', '\\\\').replace('"', '\\"')


def _format_rfc3339(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat().replace('+00:00', 'Z')


def _extract_trace_id_from_gcp_field(raw_trace: Any) -> str | None:
    if not isinstance(raw_trace, str) or not raw_trace.strip():
        return None
    tail = raw_trace.strip().rsplit('/', maxsplit=1)[-1]
    return tail.lower() if tail else None


def _extract_proto_payload_message(proto: dict[str, Any]) -> str:
    # Handle App Engine request logs (protoPayload with method, resource, status, line[]) and audit/error protos.
    lines = proto.get('line')
    if isinstance(lines, list):
        error_lines = [
            str(item.get('logMessage', '')).strip()
            for item in lines
            if isinstance(item, dict) and str(item.get('severity', '')).upper() in ('ERROR', 'CRITICAL', 'WARNING')
        ]
        non_empty = [msg for msg in error_lines if msg]
        if non_empty:
            return non_empty[0]

    method = proto.get('method')
    resource = proto.get('resource')
    status = proto.get('status')
    if method and resource:
        latency = proto.get('latency')
        suffix = f' ({latency})' if latency else ''
        status_str = f' -> HTTP {status}' if isinstance(status, int) else ''
        return f'{method} {resource}{status_str}{suffix}'

    if isinstance(status, dict) and status.get('message'):
        return str(status['message'])
    return json.dumps(proto, ensure_ascii=False)


class GcpLoggingClient:
    def __init__(
        self,
        *,
        backend_name: str,
        project_id: str,
        base_url: str,
        http_client: httpx.AsyncClient,
        token_provider: TokenProvider,
        template_service: LogTemplateService,
        resource_type: str | None = None,
        service_label_key: str | None = None,
        log_name: str | None = None,
        extra_filter: str | None = None,
        quota_project_id: str | None = None,
    ) -> None:
        self.__backend_name = backend_name
        self.__project_id = project_id.strip()
        self.__base_url = base_url.rstrip('/')
        self.__http_client = http_client
        self.__token_provider = token_provider
        self.__template_service = template_service
        self.__resource_type = resource_type
        self.__service_label_key = service_label_key
        self.__log_name = log_name
        self.__extra_filter = extra_filter
        self.__quota_project_id = quota_project_id

    async def __build_headers(self) -> dict[str, str]:
        token = await self.__token_provider()
        headers = {'Authorization': f'Bearer {token}'}
        if self.__quota_project_id:
            headers['x-goog-user-project'] = self.__quota_project_id
        return headers

    async def check_connectivity(self) -> bool:
        headers = await self.__build_headers()
        response = await self.__http_client.get(
            f'{self.__base_url}/v2/projects/{self.__project_id}/logs',
            params={'pageSize': 1},
            headers=headers,
        )
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(
                self.__backend_name,
                f'Cloud Logging returned HTTP {response.status_code} for project {self.__project_id}.',
            )
        return response.status_code == 200

    def build_filter(self, query: LogQuery) -> str:
        opts = query.binding_options
        clauses: list[str] = [
            f'timestamp>="{_format_rfc3339(query.window.start)}"',
            f'timestamp<="{_format_rfc3339(query.window.end)}"',
        ]

        resource_type = opts.get('resource_type', self.__resource_type)
        if isinstance(resource_type, str) and resource_type.strip():
            rt = resource_type.strip()
            clauses.append(f'resource.type="{_escape_gcp_literal(rt)}"')
        else:
            rt = None

        selector = query.service_selector.strip()
        if selector and selector != '*':
            label_key_opt = opts.get('service_label_key', self.__service_label_key)
            if isinstance(label_key_opt, str) and label_key_opt.strip():
                label_key = label_key_opt.strip()
            elif rt and rt in DEFAULT_SERVICE_LABEL_BY_RESOURCE:
                label_key = DEFAULT_SERVICE_LABEL_BY_RESOURCE[rt]
            else:
                label_key = 'service_name'

            if '.' in label_key:
                clauses.append(f'{label_key}="{_escape_gcp_literal(selector)}"')
            else:
                clauses.append(f'resource.labels.{label_key}="{_escape_gcp_literal(selector)}"')

        log_name = opts.get('log_name', self.__log_name)
        if isinstance(log_name, str) and log_name.strip():
            ln = log_name.strip()
            full_log_name = ln if ln.startswith('projects/') else f'projects/{self.__project_id}/logs/{ln}'
            clauses.append(f'logName="{_escape_gcp_literal(full_log_name)}"')

        if query.min_severity is not None:
            clauses.append(f'severity>={SEVERITY_TO_GCP[query.min_severity]}')

        if query.trace_id:
            escaped_trace = _escape_gcp_literal(query.trace_id.strip())
            clauses.append(f'(trace="projects/{self.__project_id}/traces/{escaped_trace}" OR "{escaped_trace}")')

        if query.query_text:
            clauses.append(f'"{_escape_gcp_literal(query.query_text.strip())}"')

        for extra in (self.__extra_filter, opts.get('extra_filter')):
            if isinstance(extra, str) and extra.strip():
                clauses.append(f'({extra.strip()})')

        return ' AND '.join(clauses)

    async def query_logs(self, query: LogQuery) -> list[LogEntry]:
        headers = await self.__build_headers()
        filter_str = self.build_filter(query)
        entries: list[LogEntry] = []
        page_token: str | None = None

        for _ in range(MAX_PAGINATION_PAGES):
            remaining = query.limit - len(entries)
            if remaining <= 0:
                break

            body: dict[str, Any] = {
                'resourceNames': [f'projects/{self.__project_id}'],
                'filter': filter_str,
                'orderBy': 'timestamp desc',
                'pageSize': min(remaining, 1000),
            }
            if page_token:
                body['pageToken'] = page_token

            response = await self.__http_client.post(
                f'{self.__base_url}/v2/entries:list',
                json=body,
                headers=headers,
            )
            if response.status_code in (401, 403):
                raise AdapterAuthenticationError(
                    self.__backend_name,
                    f'Cloud Logging entries:list returned HTTP {response.status_code}.',
                )
            if response.status_code >= 400:
                raise AdapterQueryError(
                    self.__backend_name,
                    f'Cloud Logging query failed with HTTP {response.status_code}: {response.text[:200]}',
                )

            payload = response.json()
            raw_entries = payload.get('entries') or []
            for raw in raw_entries:
                if not isinstance(raw, dict):
                    continue
                parsed = self.__parse_entry(service=query.service, raw=raw, filter_str=filter_str)
                if query.min_severity is not None and not parsed.severity.meets_threshold(query.min_severity):
                    continue
                entries.append(parsed)
                if len(entries) >= query.limit:
                    break

            page_token = payload.get('nextPageToken')
            if not page_token:
                break

        entries.sort(key=lambda item: item.timestamp, reverse=True)
        return entries[: query.limit]

    def __parse_entry(self, *, service: str, raw: dict[str, Any], filter_str: str) -> LogEntry:
        ts_raw = raw.get('timestamp') or raw.get('receiveTimestamp')
        timestamp = parse_timestamp(ts_raw) if isinstance(ts_raw, str) and ts_raw else datetime.now(UTC)

        raw_sev = str(raw.get('severity') or 'INFO').upper()
        severity = GCP_TO_SEVERITY.get(raw_sev, Severity.INFO)

        attributes: dict[str, Any] = {}
        resource = raw.get('resource')
        if isinstance(resource, dict):
            if resource.get('type'):
                attributes['resource.type'] = resource['type']
            res_labels = resource.get('labels')
            if isinstance(res_labels, dict):
                for key, val in res_labels.items():
                    attributes[f'resource.{key}'] = val
                version_val = res_labels.get('version_id') or res_labels.get('revision_name')
                if version_val and 'version' not in attributes:
                    attributes['version'] = str(version_val)

        labels = raw.get('labels')
        if isinstance(labels, dict):
            for key, val in labels.items():
                attributes[key] = val

        http_req = raw.get('httpRequest')
        if isinstance(http_req, dict):
            for key in ('requestMethod', 'requestUrl', 'status', 'latency', 'remoteIp'):
                if key in http_req:
                    attributes[f'http.{key}'] = http_req[key]

        message = self.__extract_message(raw, attributes, http_req)
        if raw_sev == 'DEFAULT':
            severity = self.__template_service.extract_severity(message, default=severity)

        trace_id = _extract_trace_id_from_gcp_field(raw.get('trace')) or self.__template_service.extract_trace_id(message)
        span_id = str(raw['spanId']) if raw.get('spanId') else None
        template = self.__template_service.normalize_template(message)

        console_url = f'https://console.cloud.google.com/logs/query;query={quote(filter_str, safe="")}?project={self.__project_id}'
        insert_id = str(raw['insertId']) if raw.get('insertId') else None
        return LogEntry(
            timestamp=timestamp,
            service=service,
            backend=self.__backend_name,
            severity=severity,
            message=message,
            trace_id=trace_id,
            span_id=span_id,
            attributes=attributes,
            template=template,
            evidence=EvidenceRef(
                backend=self.__backend_name,
                timestamp=timestamp,
                evidence_id=insert_id,
                deep_link=console_url,
                query_hint=filter_str,
            ),
        )

    def __extract_message(
        self,
        raw: dict[str, Any],
        attributes: dict[str, Any],
        http_req: Any,
    ) -> str:
        text_payload = raw.get('textPayload')
        if isinstance(text_payload, str) and text_payload.strip():
            return text_payload.strip()

        json_payload = raw.get('jsonPayload')
        if isinstance(json_payload, dict) and json_payload:
            chosen = ''
            for key in ('message', 'msg', 'error', 'log', 'detail'):
                candidate = json_payload.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    chosen = candidate.strip()
                    break
            for key, val in json_payload.items():
                if key not in ('message', 'msg', 'log') and key not in attributes:
                    attributes[key] = val
            return chosen or json.dumps(json_payload, ensure_ascii=False)

        proto_payload = raw.get('protoPayload')
        if isinstance(proto_payload, dict) and proto_payload:
            return _extract_proto_payload_message(proto_payload)

        if isinstance(http_req, dict):
            method = http_req.get('requestMethod', 'HTTP')
            url = http_req.get('requestUrl', '/')
            status = http_req.get('status', '')
            return f'{method} {url} -> HTTP {status}'.strip()

        return '(empty log entry)'
