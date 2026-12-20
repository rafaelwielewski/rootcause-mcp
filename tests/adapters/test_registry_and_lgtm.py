import base64
import json
from datetime import datetime, timedelta, UTC

import httpx
import pytest

from rootcause_mcp.adapters.lgtm.adapter import LgtmAdapter
from rootcause_mcp.adapters.registry import build_configured_adapters
from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.enums import MetricKind, Severity, SpanStatus
from rootcause_mcp.common.errors import ConfigurationError, TraceNotFoundError
from rootcause_mcp.common.settings import AppConfig, BackendConfig, ServiceBackendBindingConfig, ServiceConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import (
    DeploymentQuery,
    ErrorGroupQuery,
    LogQuery,
    MetricQuery,
)


def _build_lgtm_mock_transport() -> httpx.MockTransport:
    now_ns = int(datetime(2026, 6, 15, 14, 20, 0, tzinfo=UTC).timestamp() * 1_000_000_000)
    span_b64 = base64.b64encode(bytes.fromhex('00f067aa0ba902b7')).decode()
    zero_parent_b64 = base64.b64encode(b'\x00' * 8).decode()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path

        if path in ('/loki/api/v1/labels', '/api/v1/status/buildinfo', '/api/echo', '/api/health'):
            return httpx.Response(200, json={'status': 'ok'})

        if path == '/loki/api/v1/query_range':
            return httpx.Response(
                200,
                json={
                    'status': 'success',
                    'data': {
                        'resultType': 'streams',
                        'result': [
                            {
                                'stream': {'service_name': 'checkout-service'},
                                'values': [
                                    [
                                        str(now_ns),
                                        (
                                            '[ERROR] PaymentSigningKeyError: Missing PAYMENT_SIGNING_KEY_V2 in v1.4.2 '
                                            '[trace_id=4bf92f3577b34da6a3ce929d0e0e4736]'
                                        ),
                                    ],
                                    [
                                        str(now_ns - 1_000_000_000),
                                        json.dumps(
                                            {
                                                'level': 'INFO',
                                                'message': 'GET /health ok',
                                                'trace_id': '11112222333344445555666677778888',
                                            },
                                        ),
                                    ],
                                ],
                            },
                        ],
                    },
                },
            )

        if path == '/api/v1/query_range':
            return httpx.Response(
                200,
                json={
                    'status': 'success',
                    'data': {
                        'resultType': 'matrix',
                        'result': [
                            {
                                'metric': {},
                                'values': [
                                    [1781532600, '0.25'],
                                    [1781532900, 'NaN'],
                                    [1781533200, '0.50'],
                                ],
                            },
                        ],
                    },
                },
            )

        if path == '/api/annotations':
            return httpx.Response(
                200,
                json=[
                    {
                        'id': 77,
                        'time': 1781532000000,
                        'tags': ['deployment', 'service:checkout-service', 'version:v1.4.2', 'commit:8c4d2a1', 'env:production'],
                        'text': 'Deployed checkout-service v1.4.2',
                        'login': 'ci-bot',
                    },
                ],
            )

        if path == '/api/traces/4bf92f3577b34da6a3ce929d0e0e4736':
            return httpx.Response(
                200,
                json={
                    'batches': [
                        {
                            'resource': {
                                'attributes': [
                                    {'key': 'service.name', 'value': {'stringValue': 'checkout-service'}},
                                ],
                            },
                            'scopeSpans': [
                                {
                                    'spans': [
                                        {
                                            'spanId': span_b64,
                                            'parentSpanId': zero_parent_b64,
                                            'name': 'POST /checkout',
                                            'startTimeUnixNano': str(now_ns - 50_000_000),
                                            'endTimeUnixNano': str(now_ns),
                                            'status': {'code': 'STATUS_CODE_ERROR', 'message': 'signing key missing'},
                                            'attributes': [
                                                {'key': 'http.response.status_code', 'value': {'intValue': '500'}},
                                            ],
                                            'events': [
                                                {
                                                    'name': 'exception',
                                                    'attributes': [
                                                        {'key': 'exception.type', 'value': {'stringValue': 'PaymentSigningKeyError'}},
                                                        {'key': 'exception.message', 'value': {'stringValue': 'Missing key'}},
                                                    ],
                                                },
                                            ],
                                        },
                                    ],
                                },
                            ],
                        },
                    ],
                },
            )

        return httpx.Response(404, json={'error': 'not found'})

    return httpx.MockTransport(handler)


async def test_should_query_logs_errors_metrics_traces_and_deployments_through_lgtm_adapter() -> None:
    # Given
    transport = _build_lgtm_mock_transport()
    backend_cfg = BackendConfig(
        type='lgtm',
        options={
            'grafana_url': 'http://grafana.test',
            'loki_url': 'http://loki.test',
            'tempo_url': 'http://tempo.test',
            'prometheus_url': 'http://prom.test',
            'grafana_api_token': 'read-only-token',
        },
    )
    now = datetime(2026, 6, 15, 14, 30, 0, tzinfo=UTC)
    window = TimeWindow(start=now - timedelta(hours=1), end=now)

    async with httpx.AsyncClient(transport=transport) as client:
        sut = LgtmAdapter('local_lgtm', backend_cfg, client)

        # When
        healthy = await sut.check_connectivity()
        logs = await sut.query_logs(
            LogQuery(service='checkout-service', service_selector='checkout-service', window=window),
        )
        errors = await sut.query_error_groups(
            ErrorGroupQuery(service='checkout-service', service_selector='checkout-service', window=window),
        )
        metrics = await sut.query_metrics(
            MetricQuery(
                service='checkout-service',
                service_selector='checkout-service',
                window=window,
                metric_kinds=[MetricKind.REQUEST_RATE, MetricKind.ERROR_RATE, MetricKind.LATENCY_P95, MetricKind.THROTTLES],
            ),
        )
        custom_metric = await sut.query_metrics(
            MetricQuery(
                service='checkout-service',
                service_selector='checkout-service',
                window=window,
                custom_query='up',
            ),
        )
        deployments = await sut.list_deployments(
            DeploymentQuery(service='checkout-service', service_selector='checkout-service', window=window),
        )
        trace_summary = await sut.get_trace('4bf92f3577b34da6a3ce929d0e0e4736', window=window)

        # Then
        assert healthy is True
        assert len(logs) == 2
        assert logs[0].severity == Severity.ERROR
        assert logs[0].trace_id == '4bf92f3577b34da6a3ce929d0e0e4736'
        assert len(errors) == 1
        assert errors[0].release == 'v1.4.2'
        assert len(metrics) == 4
        assert metrics[0].summary_avg == 0.375
        assert len(custom_metric) == 1
        assert len(deployments) == 1
        assert deployments[0].version == 'v1.4.2'
        assert deployments[0].commit_sha == '8c4d2a1'
        assert trace_summary.span_count == 1
        assert trace_summary.spans[0].span_id == '00f067aa0ba902b7'
        assert trace_summary.spans[0].parent_span_id is None
        assert trace_summary.spans[0].status == SpanStatus.ERROR

        with pytest.raises(TraceNotFoundError):
            await sut.get_trace('00000000000000000000000000000000')


async def test_should_raise_configuration_error_when_registry_encounters_unknown_adapter_type() -> None:
    # Given
    app_cfg = AppConfig(
        backends={'mystery': BackendConfig(type='nonexistent_vendor')},
        services={'api': ServiceConfig(backends=[ServiceBackendBindingConfig(backend='mystery')])},
    )

    # When / Then
    async with httpx.AsyncClient() as client:
        with pytest.raises(ConfigurationError, match='Unknown adapter type'):
            build_configured_adapters(app_cfg, client)


async def test_should_discover_plugin_class_and_factory_via_entry_points_while_skipping_broken_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    from rootcause_mcp.adapters import registry
    from rootcause_mcp.common.enums import AdapterCapability
    from rootcause_mcp.domain.contracts.telemetry_adapter import TelemetryAdapter

    class CustomPluginAdapter(TelemetryAdapter):
        def __init__(self, name: str, config: BackendConfig, http_client: httpx.AsyncClient) -> None:
            super().__init__(name)
            self.__config = config
            self.__http_client = http_client

        @property
        def backend_type(self) -> str:
            return self.__config.type

        @property
        def capabilities(self) -> frozenset[AdapterCapability]:
            return frozenset({AdapterCapability.LOGS})

        async def check_connectivity(self) -> bool:
            return self.__http_client is not None

    def custom_factory(name: str, config: BackendConfig, http_client: httpx.AsyncClient) -> TelemetryAdapter:
        return CustomPluginAdapter(name=name, config=config, http_client=http_client)

    class FakeEntryPoint:
        def __init__(self, name: str, target: object | None = None, error: Exception | None = None) -> None:
            self.name = name
            self.__target = target
            self.__error = error

        def load(self) -> object:
            if self.__error is not None:
                raise self.__error
            return self.__target

    fake_eps = [
        FakeEntryPoint('lgtm', target=CustomPluginAdapter),
        FakeEntryPoint('plugin_cls', target=CustomPluginAdapter),
        FakeEntryPoint('plugin_fn', target=custom_factory),
        FakeEntryPoint('broken_ep', error=ImportError('missing optional SDK')),
        FakeEntryPoint('not_callable_ep', target='not-a-callable'),
    ]
    monkeypatch.setattr(registry, 'entry_points', lambda *, group: fake_eps if group == registry.ADAPTER_ENTRYPOINT_GROUP else [])

    app_cfg = AppConfig(
        backends={
            'from_class': BackendConfig(type='plugin_cls'),
            'from_factory': BackendConfig(type='plugin_fn'),
        },
        services={
            'svc': ServiceConfig(
                backends=[
                    ServiceBackendBindingConfig(backend='from_class'),
                    ServiceBackendBindingConfig(backend='from_factory'),
                ],
            ),
        },
    )

    # When
    discovered = registry.discover_adapter_builders()
    async with httpx.AsyncClient() as client:
        adapters = build_configured_adapters(app_cfg, client)

    # Then
    assert discovered['lgtm'] is registry.BUILTIN_ADAPTER_BUILDERS['lgtm']
    assert 'plugin_cls' in discovered
    assert 'plugin_fn' in discovered
    assert 'broken_ep' not in discovered
    assert 'not_callable_ep' not in discovered
    assert isinstance(adapters['from_class'], CustomPluginAdapter)
    assert isinstance(adapters['from_factory'], CustomPluginAdapter)


async def test_should_raise_configuration_error_when_plugin_builder_returns_non_adapter() -> None:
    # Given
    app_cfg = AppConfig(
        backends={'bad_plugin': BackendConfig(type='bad_type')},
        services={'svc': ServiceConfig(backends=[ServiceBackendBindingConfig(backend='bad_plugin')])},
    )

    def _invalid_builder(_name: str, _cfg: BackendConfig, _client: httpx.AsyncClient) -> object:
        return {'not': 'an adapter'}

    # When / Then
    async with httpx.AsyncClient() as client:
        with pytest.raises(ConfigurationError, match='expected TelemetryAdapter'):
            build_configured_adapters(app_cfg, client, extra_builders={'bad_type': _invalid_builder})  # type: ignore[dict-item]
