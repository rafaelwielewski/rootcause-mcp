import json
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from opentelemetry import metrics, propagate, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode


class LokiHttpLogShipper:
    def __init__(self, service_name: str, loki_url: str, *, structured_json: bool) -> None:
        self.__service_name = service_name
        self.__push_url = f'{loki_url.rstrip("/")}/loki/api/v1/push'
        self.__structured_json = structured_json
        self.__client = httpx.AsyncClient(timeout=2.5)

    async def emit(
        self,
        level: str,
        message: str,
        *,
        trace_id: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        ts_ns = str(time.time_ns())
        if self.__structured_json:
            body_obj: dict[str, Any] = {
                'level': level.upper(),
                'message': message,
            }
            if trace_id:
                body_obj['trace_id'] = trace_id
            if extra:
                body_obj.update(extra)
            line = json.dumps(body_obj)
            stream_labels = {
                'service_name': self.__service_name,
                'severity_text': level.upper(),
            }
        else:
            # Intentionally plain unstructured text with only service_name label to mimic real-world stdout logs.
            trace_suffix = f' [trace_id={trace_id}]' if trace_id else ''
            line = f'[{level.upper()}] {message}{trace_suffix}'
            stream_labels = {
                'service_name': self.__service_name,
            }

        payload = {
            'streams': [
                {
                    'stream': stream_labels,
                    'values': [[ts_ns, line]],
                },
            ],
        }
        try:
            await self.__client.post(self.__push_url, json=payload)
        except Exception:
            pass


def current_trace_id_hex() -> str | None:
    span = trace.get_current_span()
    ctx = span.get_span_context()
    if ctx and ctx.is_valid:
        return format(ctx.trace_id, '032x')
    return None


def inject_trace_headers(headers: dict[str, str] | None = None) -> dict[str, str]:
    carrier = dict(headers or {})
    propagate.inject(carrier)
    return carrier


def setup_service_telemetry(
    app: FastAPI,
    *,
    service_name: str,
    service_version: str = 'v1.0.0',
    structured_json_logs: bool = True,
) -> tuple[trace.Tracer, LokiHttpLogShipper]:
    otlp_base = os.environ.get('OTEL_EXPORTER_OTLP_ENDPOINT', 'http://otel-lgtm:4318').rstrip('/')
    loki_url = os.environ.get('LOKI_URL', 'http://otel-lgtm:3100')

    resource = Resource.create(
        {
            'service.name': service_name,
            'service.version': service_version,
            'deployment.environment': 'production',
        },
    )

    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(endpoint=f'{otlp_base}/v1/traces'),
            schedule_delay_millis=1000,
        ),
    )
    trace.set_tracer_provider(tracer_provider)
    tracer = trace.get_tracer(service_name)

    metric_reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(endpoint=f'{otlp_base}/v1/metrics'),
        export_interval_millis=2000,
    )
    http_duration_view = View(
        instrument_name='http.server.request.duration',
        aggregation=ExplicitBucketHistogramAggregation(
            boundaries=(0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0),
        ),
    )
    meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader], views=[http_duration_view])
    metrics.set_meter_provider(meter_provider)
    meter = metrics.get_meter(service_name)

    duration_histogram = meter.create_histogram(
        name='http.server.request.duration',
        unit='s',
        description='Duration of HTTP server requests in seconds.',
    )

    log_shipper = LokiHttpLogShipper(
        service_name=service_name,
        loki_url=loki_url,
        structured_json=structured_json_logs,
    )

    @app.middleware('http')
    async def otel_http_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        route_path = request.url.path
        if route_path.startswith('/internal/'):
            return await call_next(request)

        parent_ctx = propagate.extract(dict(request.headers))
        span_name = f'{request.method} {route_path}'
        started = time.perf_counter()
        status_code = 500

        with tracer.start_as_current_span(span_name, context=parent_ctx, kind=SpanKind.SERVER) as span:
            span.set_attribute('http.request.method', request.method)
            span.set_attribute('http.route', route_path)
            try:
                response = await call_next(request)
                status_code = response.status_code
            except Exception as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                raise
            finally:
                elapsed_s = max(0.0, time.perf_counter() - started)
                span.set_attribute('http.response.status_code', status_code)
                if status_code >= 500:
                    span.set_status(Status(StatusCode.ERROR, f'HTTP {status_code}'))
                else:
                    span.set_status(Status(StatusCode.OK))
                duration_histogram.record(
                    elapsed_s,
                    attributes={
                        'http.request.method': request.method,
                        'http.route': route_path,
                        'http.response.status_code': str(status_code),
                    },
                )
            return response

    return tracer, log_shipper
