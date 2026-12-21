import asyncio
from datetime import UTC
from typing import Any

from rootcause_mcp.adapters.aws_cloudwatch.session import is_aws_auth_error
from rootcause_mcp.common.enums import MetricKind
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError
from rootcause_mcp.domain.contracts.telemetry_adapter import MetricQuery
from rootcause_mcp.domain.entities.evidence import EvidenceRef
from rootcause_mcp.domain.entities.metric import MetricPoint, MetricSeries

# Maps normalized MetricKind to (metric_name, stat, unit) per AWS namespace.
NAMESPACE_METRIC_SPECS: dict[str, dict[MetricKind, tuple[str, str, str]]] = {
    'AWS/Lambda': {
        MetricKind.REQUEST_RATE: ('Invocations', 'Sum', 'req/s'),
        MetricKind.ERROR_RATE: ('Errors', 'Sum', 'ratio'),
        MetricKind.LATENCY_P95: ('Duration', 'p95', 'ms'),
        MetricKind.LATENCY_P99: ('Duration', 'p99', 'ms'),
        MetricKind.LATENCY_P50: ('Duration', 'p50', 'ms'),
        MetricKind.THROTTLES: ('Throttles', 'Sum', 'count'),
    },
    'AWS/ApiGateway': {
        MetricKind.REQUEST_RATE: ('Count', 'Sum', 'req/s'),
        MetricKind.ERROR_RATE: ('5XXError', 'Sum', 'ratio'),
        MetricKind.LATENCY_P95: ('Latency', 'p95', 'ms'),
        MetricKind.LATENCY_P99: ('Latency', 'p99', 'ms'),
        MetricKind.LATENCY_P50: ('Latency', 'p50', 'ms'),
        MetricKind.THROTTLES: ('4XXError', 'Sum', 'count'),
    },
}

DEFAULT_DIMENSION_BY_NAMESPACE: dict[str, str] = {
    'AWS/Lambda': 'FunctionName',
    'AWS/ApiGateway': 'ApiName',
}


def _choose_period_seconds(duration_seconds: float, explicit_step: int | None) -> int:
    if explicit_step is not None and explicit_step >= 60:
        return int(explicit_step // 60) * 60
    if duration_seconds <= 3600:
        return 60
    if duration_seconds <= 21600:
        return 300
    return 900


class CloudWatchMetricsClient:
    def __init__(
        self,
        *,
        backend_name: str,
        region: str,
        cw_client: Any,
        default_namespace: str = 'AWS/Lambda',
    ) -> None:
        self.__backend_name = backend_name
        self.__region = region
        self.__cw_client = cw_client
        self.__default_namespace = default_namespace

    async def query_metrics(self, query: MetricQuery) -> list[MetricSeries]:
        opts = query.binding_options
        namespace = str(opts.get('namespace', self.__default_namespace)).strip() or 'AWS/Lambda'
        specs = NAMESPACE_METRIC_SPECS.get(namespace, NAMESPACE_METRIC_SPECS['AWS/Lambda'])

        dim_name = str(opts.get('dimension_name') or DEFAULT_DIMENSION_BY_NAMESPACE.get(namespace, 'FunctionName'))
        dim_value = str(opts.get('dimension_value') or query.service_selector).strip()
        dimensions = [{'Name': dim_name, 'Value': dim_value}]
        extra_dims = opts.get('extra_dimensions')
        if isinstance(extra_dims, dict):
            for key, val in extra_dims.items():
                dimensions.append({'Name': str(key), 'Value': str(val)})

        period = _choose_period_seconds(query.window.duration_seconds, query.step_seconds)
        requested_kinds = (
            list(query.metric_kinds) if query.metric_kinds else [MetricKind.REQUEST_RATE, MetricKind.ERROR_RATE, MetricKind.LATENCY_P95]
        )

        metric_data_queries: list[dict[str, Any]] = []
        id_to_kind: dict[str, tuple[MetricKind, str, str]] = {}
        need_invocations_for_ratio = MetricKind.ERROR_RATE in requested_kinds and MetricKind.REQUEST_RATE not in requested_kinds

        if need_invocations_for_ratio:
            req_name, req_stat, _ = specs[MetricKind.REQUEST_RATE]
            metric_data_queries.append(
                {
                    'Id': 'm_req_base',
                    'MetricStat': {
                        'Metric': {'Namespace': namespace, 'MetricName': req_name, 'Dimensions': dimensions},
                        'Period': period,
                        'Stat': req_stat,
                    },
                    'ReturnData': True,
                },
            )

        for idx, kind in enumerate(requested_kinds):
            spec = specs.get(kind)
            if spec is None:
                continue
            metric_name, stat, unit = spec
            qid = f'm_{idx}'
            id_to_kind[qid] = (kind, metric_name, unit)
            metric_data_queries.append(
                {
                    'Id': qid,
                    'MetricStat': {
                        'Metric': {'Namespace': namespace, 'MetricName': metric_name, 'Dimensions': dimensions},
                        'Period': period,
                        'Stat': stat,
                    },
                    'ReturnData': True,
                },
            )

        if not metric_data_queries:
            return []

        try:
            response = await asyncio.to_thread(
                self.__cw_client.get_metric_data,
                MetricDataQueries=metric_data_queries,
                StartTime=query.window.start,
                EndTime=query.window.end,
                ScanBy='TimestampAscending',
            )
        except Exception as exc:
            if is_aws_auth_error(exc):
                raise AdapterAuthenticationError(
                    self.__backend_name,
                    f'CloudWatch GetMetricData access denied: {exc}',
                ) from exc
            raise AdapterQueryError(
                self.__backend_name,
                f'CloudWatch GetMetricData failed: {exc}',
            ) from exc

        results_by_id: dict[str, dict[str, Any]] = {
            str(item['Id']): item for item in (response.get('MetricDataResults') or []) if isinstance(item, dict) and item.get('Id')
        }

        # Build request count map by timestamp for computing normalized error_rate ratio.
        req_qid = (
            'm_req_base'
            if need_invocations_for_ratio
            else next(
                (qid for qid, (k, _, _) in id_to_kind.items() if k == MetricKind.REQUEST_RATE),
                None,
            )
        )
        req_counts_by_ts: dict[float, float] = {}
        if req_qid and req_qid in results_by_id:
            req_res = results_by_id[req_qid]
            for ts, val in zip(req_res.get('Timestamps') or [], req_res.get('Values') or [], strict=False):
                req_counts_by_ts[ts.astimezone(UTC).timestamp()] = float(val)

        series_list: list[MetricSeries] = []
        console_url = f'https://{self.__region}.console.aws.amazon.com/cloudwatch/home?region={self.__region}#metricsV2:'

        for qid, (kind, metric_name, unit) in id_to_kind.items():
            raw = results_by_id.get(qid)
            if raw is None:
                continue
            points: list[MetricPoint] = []
            for ts, val in zip(raw.get('Timestamps') or [], raw.get('Values') or [], strict=False):
                ts_utc = ts.astimezone(UTC)
                numeric = float(val)
                if kind == MetricKind.REQUEST_RATE:
                    numeric = round(numeric / float(period), 4)
                elif kind == MetricKind.ERROR_RATE:
                    denom = req_counts_by_ts.get(ts_utc.timestamp(), 0.0)
                    numeric = round(numeric / denom, 6) if denom > 0 else 0.0
                points.append(MetricPoint(timestamp=ts_utc, value=numeric))

            values = [pt.value for pt in points]
            summary_avg = round(sum(values) / len(values), 4) if values else None
            summary_max = round(max(values), 4) if values else None
            summary_latest = round(values[-1], 4) if values else None

            series = MetricSeries(
                service=query.service,
                backend=self.__backend_name,
                metric_kind=kind,
                metric_name=f'{namespace}/{metric_name}',
                unit=unit,
                points=points,
                summary_avg=summary_avg,
                summary_max=summary_max,
                summary_latest=summary_latest,
                evidence=EvidenceRef(
                    backend=self.__backend_name,
                    timestamp=query.window.end,
                    deep_link=console_url,
                    query_hint=f'{namespace} {metric_name} {dim_name}={dim_value}',
                ),
            )
            series_list.append(series)

        return series_list
