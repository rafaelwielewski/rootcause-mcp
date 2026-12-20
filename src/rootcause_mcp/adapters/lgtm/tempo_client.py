import base64
import json
import re
from datetime import datetime, UTC
from typing import Any
from urllib.parse import quote

import httpx

from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.enums import SpanStatus
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError, TraceNotFoundError
from rootcause_mcp.domain.entities.evidence import EvidenceRef
from rootcause_mcp.domain.entities.trace import BottleneckSpan, SpanNode, TraceSummary

HEX_ID_PATTERN = re.compile(r'^[0-9a-fA-F]+$')


def _normalize_span_id(raw_id: str | None) -> str | None:
    if not raw_id:
        return None
    if HEX_ID_PATTERN.match(raw_id) and len(raw_id) in (16, 32):
        return raw_id.lower()
    try:
        decoded = base64.b64decode(raw_id, validate=True)
        if decoded:
            if all(b == 0 for b in decoded):
                return None
            return decoded.hex()
    except Exception:
        pass
    return raw_id


def _extract_otlp_attributes(attr_list: list[dict[str, Any]] | None) -> dict[str, Any]:
    extracted: dict[str, Any] = {}
    for item in attr_list or []:
        key = item.get('key')
        val_obj = item.get('value')
        if not key or not isinstance(val_obj, dict):
            continue
        for value_key in ('stringValue', 'intValue', 'doubleValue', 'boolValue'):
            if value_key in val_obj:
                raw_val = val_obj[value_key]
                extracted[str(key)] = int(raw_val) if value_key == 'intValue' and str(raw_val).lstrip('-').isdigit() else raw_val
                break
    return extracted


class TempoClient:
    def __init__(
        self,
        *,
        backend_name: str,
        base_url: str,
        grafana_url: str,
        http_client: httpx.AsyncClient,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.__backend_name = backend_name
        self.__base_url = base_url.rstrip('/')
        self.__grafana_url = grafana_url.rstrip('/')
        self.__http_client = http_client
        self.__headers = headers or {}

    async def check_connectivity(self) -> bool:
        response = await self.__http_client.get(f'{self.__base_url}/api/echo', headers=self.__headers)
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(self.__backend_name, f'Tempo returned HTTP {response.status_code}.')
        return response.status_code == 200

    async def search_trace_ids(
        self,
        service_selector: str,
        window: TimeWindow,
        *,
        min_duration_ms: int | None = None,
        errors_only: bool = False,
        limit: int = 5,
    ) -> list[str]:
        predicates = [f'resource.service.name = "{service_selector}"']
        if errors_only:
            predicates.append('status = error')
        traceql = f'{{ {" && ".join(predicates)} }}'
        params: dict[str, str | int] = {
            'q': traceql,
            'start': int(window.start.timestamp()),
            'end': int(window.end.timestamp()),
            'limit': limit,
        }
        if min_duration_ms is not None and min_duration_ms > 0:
            params['minDuration'] = f'{min_duration_ms}ms'

        response = await self.__http_client.get(
            f'{self.__base_url}/api/search',
            params=params,
            headers=self.__headers,
        )
        if response.status_code >= 400:
            return []
        traces = response.json().get('traces', []) or []
        return [str(item['traceID']).lower() for item in traces if 'traceID' in item]

    async def search_error_trace_ids(self, service_selector: str, window: TimeWindow, limit: int = 5) -> list[str]:
        return await self.search_trace_ids(service_selector, window, errors_only=True, limit=limit)

    async def get_trace(self, trace_id: str) -> TraceSummary:
        clean_trace_id = trace_id.strip().lower()
        req_headers = {'Accept': 'application/json', **self.__headers}
        response = await self.__http_client.get(
            f'{self.__base_url}/api/traces/{clean_trace_id}',
            headers=req_headers,
        )
        if response.status_code == 404:
            raise TraceNotFoundError(clean_trace_id)
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(self.__backend_name, f'Tempo returned HTTP {response.status_code}.')
        if response.status_code >= 400:
            raise AdapterQueryError(
                self.__backend_name,
                f'Tempo trace fetch failed with HTTP {response.status_code}: {response.text[:200]}',
            )

        payload = response.json()
        batches = payload.get('batches') or payload.get('resourceSpans') or []
        spans: list[SpanNode] = []

        for batch in batches:
            res_attrs = _extract_otlp_attributes(batch.get('resource', {}).get('attributes'))
            service_name = str(res_attrs.get('service.name', 'unknown-service'))
            scope_blocks = batch.get('scopeSpans') or batch.get('instrumentationLibrarySpans') or []
            for scope_block in scope_blocks:
                for raw_span in scope_block.get('spans', []) or []:
                    spans.append(self.__parse_span(service_name=service_name, raw_span=raw_span))

        if not spans:
            raise TraceNotFoundError(clean_trace_id)

        spans.sort(key=lambda s: s.start_time)
        root_candidates = [s for s in spans if s.parent_span_id is None]
        root_span = root_candidates[0] if root_candidates else spans[0]

        min_start_ns = min(s.start_time.timestamp() for s in spans)
        max_end_ns = max(s.start_time.timestamp() + (s.duration_ms / 1000.0) for s in spans)
        total_duration_ms = round(max((max_end_ns - min_start_ns) * 1000.0, root_span.duration_ms), 3)

        services_involved = sorted({s.service for s in spans})
        error_count = sum(1 for s in spans if s.status == SpanStatus.ERROR)

        ranked_spans = sorted(
            spans,
            key=lambda s: (1 if s.status == SpanStatus.ERROR else 0, s.duration_ms),
            reverse=True,
        )[:5]
        bottlenecks = [
            BottleneckSpan(
                span_id=s.span_id,
                service=s.service,
                operation=s.operation,
                duration_ms=s.duration_ms,
                share_of_trace_pct=round(min(100.0, (s.duration_ms / total_duration_ms) * 100.0), 2) if total_duration_ms > 0 else 0.0,
                is_error=s.status == SpanStatus.ERROR,
                error_message=s.error_message,
            )
            for s in ranked_spans
        ]

        deep_link = f'{self.__grafana_url}/explore?left={quote(json.dumps({"queries": [{"query": clean_trace_id}]}))}'
        evidence = EvidenceRef(
            backend=self.__backend_name,
            timestamp=root_span.start_time,
            evidence_id=clean_trace_id,
            deep_link=deep_link,
            query_hint=clean_trace_id,
        )

        return TraceSummary(
            trace_id=clean_trace_id,
            backend=self.__backend_name,
            root_service=root_span.service,
            root_operation=root_span.operation,
            start_time=root_span.start_time,
            duration_ms=total_duration_ms,
            span_count=len(spans),
            error_count=error_count,
            services_involved=services_involved,
            bottlenecks=bottlenecks,
            spans=spans,
            evidence=evidence,
        )

    def __parse_span(self, *, service_name: str, raw_span: dict[str, Any]) -> SpanNode:
        span_id = _normalize_span_id(raw_span.get('spanId')) or 'unknown'
        parent_id = _normalize_span_id(raw_span.get('parentSpanId'))
        start_ns = int(raw_span.get('startTimeUnixNano', 0))
        end_ns = int(raw_span.get('endTimeUnixNano', start_ns))
        duration_ms = round(max(0.0, (end_ns - start_ns) / 1_000_000.0), 3)
        start_time = datetime.fromtimestamp(start_ns / 1_000_000_000.0, tz=UTC)

        attrs = _extract_otlp_attributes(raw_span.get('attributes'))
        status_block = raw_span.get('status') or {}
        raw_code = status_block.get('code')
        is_error = raw_code in ('STATUS_CODE_ERROR', 2, '2', 'ERROR')
        http_status = attrs.get('http.response.status_code') or attrs.get('http.status_code')
        if isinstance(http_status, int) and http_status >= 500:
            is_error = True

        error_msg: str | None = status_block.get('message') or None
        for event in raw_span.get('events') or []:
            if event.get('name') == 'exception':
                ev_attrs = _extract_otlp_attributes(event.get('attributes'))
                exc_type = ev_attrs.get('exception.type', 'Exception')
                exc_val = ev_attrs.get('exception.message', '')
                error_msg = f'{exc_type}: {exc_val}'.strip(': ')
                is_error = True
                break

        status = SpanStatus.ERROR if is_error else (SpanStatus.OK if raw_code in ('STATUS_CODE_OK', 1, '1') else SpanStatus.UNSET)
        return SpanNode(
            span_id=span_id,
            parent_span_id=parent_id,
            service=service_name,
            operation=str(raw_span.get('name', 'unknown')),
            start_time=start_time,
            duration_ms=duration_ms,
            status=status,
            error_message=error_msg,
            attributes=attrs,
        )
