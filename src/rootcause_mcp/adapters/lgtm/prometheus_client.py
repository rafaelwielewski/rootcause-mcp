import json
import math
from datetime import datetime, UTC
from urllib.parse import quote

import httpx

from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.enums import MetricKind
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError
from rootcause_mcp.domain.contracts.telemetry_adapter import MetricQuery
from rootcause_mcp.domain.entities.evidence import EvidenceRef
from rootcause_mcp.domain.entities.metric import BaselineComparison, MetricPoint, MetricSeries


def _escape_prom_label(value: str) -> str:
    return value.replace('\\', '\\\\').replace('"', '\\"')


class PrometheusClient:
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
        response = await self.__http_client.get(f'{self.__base_url}/api/v1/status/buildinfo', headers=self.__headers)
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(self.__backend_name, f'Prometheus returned HTTP {response.status_code}.')
        return response.status_code == 200

    def build_promql_for_kind(self, kind: MetricKind, selector: str) -> tuple[str, str, str]:
        sel = _escape_prom_label(selector)
        if kind == MetricKind.REQUEST_RATE:
            expr = (
                f'sum(rate(http_server_request_duration_seconds_count{{service_name="{sel}"}}[1m])) '
                f'or sum(rate(http_server_request_duration_seconds_count{{job="{sel}"}}[1m]))'
            )
            return expr, 'http_request_rate', 'req/s'

        if kind == MetricKind.ERROR_RATE:
            expr = (
                f'(sum(rate(http_server_request_duration_seconds_count{{service_name="{sel}",http_response_status_code=~"5.."}}[1m])) '
                f'or vector(0)) / clamp_min(sum(rate(http_server_request_duration_seconds_count{{service_name="{sel}"}}[1m])), 1e-9) '
                f'or ((sum(rate(http_server_request_duration_seconds_count{{job="{sel}",http_response_status_code=~"5.."}}[1m])) '
                f'or vector(0)) / clamp_min(sum(rate(http_server_request_duration_seconds_count{{job="{sel}"}}[1m])), 1e-9))'
            )
            return expr, 'http_5xx_error_ratio', 'ratio'

        if kind == MetricKind.THROTTLES:
            expr = (
                f'sum(rate(http_server_request_duration_seconds_count{{service_name="{sel}",http_response_status_code="429"}}[1m])) '
                f'or sum(rate(http_server_request_duration_seconds_count{{job="{sel}",http_response_status_code="429"}}[1m]))'
            )
            return expr, 'http_429_rate', 'req/s'

        quantile_map = {
            MetricKind.LATENCY_P50: ('0.50', 'http_latency_p50_ms'),
            MetricKind.LATENCY_P95: ('0.95', 'http_latency_p95_ms'),
            MetricKind.LATENCY_P99: ('0.99', 'http_latency_p99_ms'),
        }
        quantile, metric_name = quantile_map[kind]
        expr = (
            f'1000 * (histogram_quantile({quantile}, sum by (le) '
            f'(rate(http_server_request_duration_seconds_bucket{{service_name="{sel}"}}[1m]))) '
            f'or histogram_quantile({quantile}, sum by (le) '
            f'(rate(http_server_request_duration_seconds_bucket{{job="{sel}"}}[1m]))))'
        )
        return expr, metric_name, 'ms'

    async def query_metrics(self, query: MetricQuery) -> list[MetricSeries]:
        step = query.step_seconds or max(15, int(query.window.duration_seconds // 30))

        if query.custom_query:
            return [
                await self.__execute_single_series(
                    service=query.service,
                    kind=MetricKind.CUSTOM,
                    metric_name='custom_promql',
                    unit='',
                    promql=query.custom_query,
                    window=query.window,
                    step=step,
                ),
            ]

        kinds = query.metric_kinds or [
            MetricKind.REQUEST_RATE,
            MetricKind.ERROR_RATE,
            MetricKind.LATENCY_P95,
        ]
        series_list: list[MetricSeries] = []
        for kind in kinds:
            if kind == MetricKind.CUSTOM:
                continue
            promql, metric_name, unit = self.build_promql_for_kind(kind, query.service_selector)
            series = await self.__execute_single_series(
                service=query.service,
                kind=kind,
                metric_name=metric_name,
                unit=unit,
                promql=promql,
                window=query.window,
                step=step,
            )
            series_list.append(series)
        return series_list

    async def __execute_single_series(
        self,
        *,
        service: str,
        kind: MetricKind,
        metric_name: str,
        unit: str,
        promql: str,
        window: TimeWindow,
        step: int,
    ) -> MetricSeries:
        current_points = await self.__query_range(promql, window, step)
        baseline_points = await self.__query_range(promql, window.previous_baseline(), step)

        avg_val = round(sum(p.value for p in current_points) / len(current_points), 4) if current_points else None
        max_val = round(max(p.value for p in current_points), 4) if current_points else None
        latest_val = round(current_points[-1].value, 4) if current_points else None

        baseline: BaselineComparison | None = None
        if current_points and baseline_points:
            prev_avg = sum(p.value for p in baseline_points) / len(baseline_points)
            curr_avg = sum(p.value for p in current_points) / len(current_points)
            baseline = BaselineComparison.compute(previous_avg=prev_avg, current_avg=curr_avg)

        deep_link = f'{self.__grafana_url}/explore?left={quote(json.dumps({"queries": [{"expr": promql}]}))}'
        evidence = EvidenceRef(
            backend=self.__backend_name,
            timestamp=current_points[-1].timestamp if current_points else window.end,
            evidence_id=metric_name,
            deep_link=deep_link,
            query_hint=promql,
        )

        return MetricSeries(
            service=service,
            backend=self.__backend_name,
            metric_kind=kind,
            metric_name=metric_name,
            unit=unit,
            points=current_points,
            summary_avg=avg_val,
            summary_max=max_val,
            summary_latest=latest_val,
            baseline=baseline,
            evidence=evidence,
        )

    async def __query_range(self, promql: str, window: TimeWindow, step: int) -> list[MetricPoint]:
        params = {
            'query': promql,
            'start': f'{window.start.timestamp():.3f}',
            'end': f'{window.end.timestamp():.3f}',
            'step': str(step),
        }
        response = await self.__http_client.get(
            f'{self.__base_url}/api/v1/query_range',
            params=params,
            headers=self.__headers,
        )
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(self.__backend_name, f'Prometheus returned HTTP {response.status_code}.')
        if response.status_code >= 400:
            raise AdapterQueryError(
                self.__backend_name,
                f'Prometheus query failed with HTTP {response.status_code}: {response.text[:200]}',
            )

        payload = response.json()
        result_series = payload.get('data', {}).get('result', [])
        if not result_series:
            return []

        raw_values = result_series[0].get('values', [])
        points: list[MetricPoint] = []
        for ts_raw, val_raw in raw_values:
            parsed_val = float(val_raw)
            if math.isnan(parsed_val) or math.isinf(parsed_val):
                continue
            points.append(
                MetricPoint(
                    timestamp=datetime.fromtimestamp(float(ts_raw), tz=UTC),
                    value=round(parsed_val, 6),
                ),
            )
        return points
