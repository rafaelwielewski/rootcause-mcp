import json
from datetime import datetime, UTC
from typing import Any
from urllib.parse import quote

import httpx

from rootcause_mcp.common.enums import Severity
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError
from rootcause_mcp.domain.contracts.telemetry_adapter import LogQuery
from rootcause_mcp.domain.entities.evidence import EvidenceRef
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.services.log_template_service import LogTemplateService


def _escape_logql_literal(value: str) -> str:
    return value.replace('\\', '\\\\').replace('"', '\\"')


class LokiClient:
    def __init__(
        self,
        *,
        backend_name: str,
        base_url: str,
        grafana_url: str,
        http_client: httpx.AsyncClient,
        template_service: LogTemplateService,
        headers: dict[str, str] | None = None,
        stream_label: str = 'service_name',
    ) -> None:
        self.__backend_name = backend_name
        self.__base_url = base_url.rstrip('/')
        self.__grafana_url = grafana_url.rstrip('/')
        self.__http_client = http_client
        self.__template_service = template_service
        self.__headers = headers or {}
        self.__stream_label = stream_label

    async def check_connectivity(self) -> bool:
        response = await self.__http_client.get(f'{self.__base_url}/loki/api/v1/labels', headers=self.__headers)
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(self.__backend_name, f'Loki returned HTTP {response.status_code}.')
        return response.status_code == 200

    def build_logql(self, query: LogQuery) -> str:
        label = str(query.binding_options.get('stream_label', self.__stream_label))
        selector = _escape_logql_literal(query.service_selector)
        parts = [f'{{{label}="{selector}"}}']
        if query.trace_id:
            escaped_trace = _escape_logql_literal(query.trace_id)
            parts.append(f'|= "{escaped_trace}"')
        if query.query_text:
            escaped_text = _escape_logql_literal(query.query_text)
            parts.append(f'|~ "(?i){escaped_text}"')
        return ' '.join(parts)

    async def query_logs(self, query: LogQuery) -> list[LogEntry]:
        logql = self.build_logql(query)
        start_ns = int(query.window.start.timestamp() * 1_000_000_000)
        end_ns = int(query.window.end.timestamp() * 1_000_000_000)
        params: dict[str, str | int] = {
            'query': logql,
            'start': str(start_ns),
            'end': str(end_ns),
            'limit': query.limit,
            'direction': 'BACKWARD',
        }

        response = await self.__http_client.get(
            f'{self.__base_url}/loki/api/v1/query_range',
            params=params,
            headers=self.__headers,
        )
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(self.__backend_name, f'Loki returned HTTP {response.status_code}.')
        if response.status_code >= 400:
            raise AdapterQueryError(
                self.__backend_name,
                f'Loki query failed with HTTP {response.status_code}: {response.text[:200]}',
            )

        payload = response.json()
        results = payload.get('data', {}).get('result', [])
        entries: list[LogEntry] = []

        for stream_block in results:
            stream_labels: dict[str, Any] = stream_block.get('stream', {}) or {}
            values: list[list[Any]] = stream_block.get('values', []) or []
            for row in values:
                if len(row) < 2:
                    continue
                raw_ts = str(row[0])
                raw_line = str(row[1])
                structured_meta: dict[str, Any] = row[2] if len(row) > 2 and isinstance(row[2], dict) else {}
                parsed = self.__parse_entry(
                    service=query.service,
                    raw_ts_ns=raw_ts,
                    raw_line=raw_line,
                    stream_labels=stream_labels,
                    structured_meta=structured_meta,
                    logql=logql,
                )
                if query.min_severity is not None and not parsed.severity.meets_threshold(query.min_severity):
                    continue
                entries.append(parsed)

        entries.sort(key=lambda item: item.timestamp, reverse=True)
        return entries[: query.limit]

    def __parse_entry(
        self,
        *,
        service: str,
        raw_ts_ns: str,
        raw_line: str,
        stream_labels: dict[str, Any],
        structured_meta: dict[str, Any],
        logql: str,
    ) -> LogEntry:
        ts_seconds = int(raw_ts_ns) / 1_000_000_000
        timestamp = datetime.fromtimestamp(ts_seconds, tz=UTC)

        attributes: dict[str, Any] = {}
        for key, val in {**stream_labels, **structured_meta}.items():
            if key not in ('service_name', 'job'):
                attributes[key] = val

        message = raw_line
        json_severity: str | None = None
        json_trace_id: str | None = None
        json_span_id: str | None = None

        stripped = raw_line.strip()
        if stripped.startswith('{') and stripped.endswith('}'):
            try:
                parsed_json = json.loads(stripped)
                if isinstance(parsed_json, dict):
                    body = parsed_json.get('message') or parsed_json.get('body') or parsed_json.get('msg')
                    if isinstance(body, str) and body.strip():
                        message = body
                    raw_sev = parsed_json.get('severity') or parsed_json.get('level')
                    if isinstance(raw_sev, str):
                        json_severity = raw_sev
                    raw_tid = parsed_json.get('trace_id') or parsed_json.get('traceid') or parsed_json.get('traceId')
                    if isinstance(raw_tid, str):
                        json_trace_id = raw_tid
                    raw_sid = parsed_json.get('span_id') or parsed_json.get('spanid') or parsed_json.get('spanId')
                    if isinstance(raw_sid, str):
                        json_span_id = raw_sid
                    for key, val in parsed_json.items():
                        if key not in ('message', 'body', 'msg', 'severity', 'level', 'trace_id', 'traceid', 'span_id'):
                            attributes.setdefault(key, val)
            except json.JSONDecodeError:
                pass

        label_severity = (
            json_severity
            or structured_meta.get('severity_text')
            or structured_meta.get('detected_level')
            or stream_labels.get('severity_text')
            or stream_labels.get('detected_level')
            or stream_labels.get('level')
        )
        if isinstance(label_severity, str) and label_severity.lower() != 'unknown':
            # Prefer explicit error markers in free-text lines when Loki auto-detects 'unknown' or 'info'.
            inferred = self.__template_service.extract_severity(message, default=Severity.from_raw(label_severity))
            label_sev_obj = Severity.from_raw(label_severity)
            severity = inferred if inferred.rank > label_sev_obj.rank else label_sev_obj
        else:
            severity = self.__template_service.extract_severity(message, default=Severity.INFO)

        raw_meta_trace = (
            json_trace_id
            or structured_meta.get('trace_id')
            or structured_meta.get('traceid')
            or structured_meta.get('traceId')
            or stream_labels.get('trace_id')
        )
        trace_id = str(raw_meta_trace).lower() if raw_meta_trace else self.__template_service.extract_trace_id(message)

        raw_meta_span = json_span_id or structured_meta.get('span_id') or structured_meta.get('spanid')
        span_id = str(raw_meta_span).lower() if raw_meta_span else None

        deep_link = f'{self.__grafana_url}/explore?left={quote(json.dumps({"queries": [{"expr": logql}]}))}'
        evidence = EvidenceRef(
            backend=self.__backend_name,
            timestamp=timestamp,
            evidence_id=trace_id or raw_ts_ns,
            deep_link=deep_link,
            query_hint=logql,
        )

        return LogEntry(
            timestamp=timestamp,
            service=service,
            backend=self.__backend_name,
            severity=severity,
            message=message or raw_line or '<empty>',
            trace_id=trace_id,
            span_id=span_id,
            attributes=attributes,
            template=self.__template_service.normalize_template(message),
            evidence=evidence,
        )
