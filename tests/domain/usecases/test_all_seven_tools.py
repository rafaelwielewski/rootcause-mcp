import asyncio

import httpx
import pytest

from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.enums import AdapterCapability
from rootcause_mcp.common.errors import AdapterQueryError, TraceNotFoundError
from rootcause_mcp.common.settings import AppConfig, BackendConfig, ServiceBackendBindingConfig, ServiceConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import LogQuery, TelemetryAdapter
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.entities.trace import TraceSummary
from rootcause_mcp.domain.services.fan_out_service import FanOutService
from rootcause_mcp.domain.services.log_template_service import LogTemplateService
from rootcause_mcp.domain.services.noise_filter_service import NoiseFilterService
from rootcause_mcp.domain.services.response_budget_service import ResponseBudgetService
from rootcause_mcp.domain.usecases.inspect_trace import InspectTraceInput, InspectTraceUsecase
from rootcause_mcp.presentation.mcp.server import create_mcp_server
from tests.adapters.test_registry_and_lgtm import _build_lgtm_mock_transport
from tests.fixtures.stubs import log_entry_stub, trace_summary_stub


class MissingOrBrokenTraceAdapter(TelemetryAdapter):
    def __init__(self, name: str, *, mode: str) -> None:
        super().__init__(name, timeout_seconds=0.05)
        self.__mode = mode

    @property
    def backend_type(self) -> str:
        return 'trace_stub'

    @property
    def capabilities(self) -> frozenset[AdapterCapability]:
        return frozenset({AdapterCapability.TRACES, AdapterCapability.LOGS})

    async def check_connectivity(self) -> bool:
        return True

    async def get_trace(self, trace_id: str, *, window: TimeWindow | None = None) -> TraceSummary:
        if self.__mode == 'not_found':
            raise TraceNotFoundError(trace_id)
        if self.__mode == 'timeout':
            await asyncio.sleep(1.0)
        if self.__mode == 'error':
            raise AdapterQueryError(self.name, 'HTTP 502 bad gateway')
        return trace_summary_stub(
            trace_id=trace_id,
            backend=self.name,
            services_involved=['checkout-service', 'unconfigured-external'],
            correlated_logs=[],
        )

    async def query_logs(self, query: LogQuery) -> list[LogEntry]:
        if self.__mode == 'error':
            raise AdapterQueryError(self.name, 'log backend unavailable')
        return [log_entry_stub(service=query.service, backend=self.name, trace_id=query.trace_id)]


async def test_should_resolve_trace_and_correlate_logs_with_partial_backend_failures() -> None:
    # Given
    config = AppConfig(
        backends={
            'tempo_primary': BackendConfig(type='trace_stub'),
            'tempo_missing': BackendConfig(type='trace_stub'),
            'tempo_slow': BackendConfig(type='trace_stub', timeout_seconds=0.05),
            'tempo_broken': BackendConfig(type='trace_stub'),
        },
        services={
            'checkout-service': ServiceConfig(
                backends=[
                    ServiceBackendBindingConfig(backend='tempo_primary'),
                    ServiceBackendBindingConfig(backend='tempo_broken'),
                ],
            ),
        },
    )
    adapters: dict[str, TelemetryAdapter] = {
        'tempo_primary': MissingOrBrokenTraceAdapter('tempo_primary', mode='ok'),
        'tempo_missing': MissingOrBrokenTraceAdapter('tempo_missing', mode='not_found'),
        'tempo_slow': MissingOrBrokenTraceAdapter('tempo_slow', mode='timeout'),
        'tempo_broken': MissingOrBrokenTraceAdapter('tempo_broken', mode='error'),
    }
    fan_out = FanOutService(config=config, adapters=adapters)
    tpl = LogTemplateService()
    noise = NoiseFilterService(config=config.noise_filter, template_service=tpl)
    budget = ResponseBudgetService(config=config.response_budget)
    sut = InspectTraceUsecase(fan_out_service=fan_out, noise_filter_service=noise, budget_service=budget)

    # When
    output = await sut.execute(InspectTraceInput(trace_id='4bf92f3577b34da6a3ce929d0e0e4736', window='1h'))

    # Then
    assert output.trace.backend == 'tempo_primary'
    assert len(output.trace.correlated_logs) == 1
    assert len(output.warnings) == 3

    only_missing = FanOutService(
        config=AppConfig(
            backends={'tempo_missing': BackendConfig(type='trace_stub')},
            services={'checkout-service': ServiceConfig(backends=[ServiceBackendBindingConfig(backend='tempo_missing')])},
        ),
        adapters={'tempo_missing': MissingOrBrokenTraceAdapter('tempo_missing', mode='not_found')},
    )
    sut_missing = InspectTraceUsecase(fan_out_service=only_missing, noise_filter_service=noise, budget_service=budget)
    with pytest.raises(TraceNotFoundError):
        await sut_missing.execute(InspectTraceInput(trace_id='0000111122223333'))


async def test_should_expose_and_execute_all_seven_mcp_tools_over_client_session() -> None:
    # Given
    from mcp.client import Client

    config = AppConfig(
        backends={
            'local_lgtm': BackendConfig(
                type='lgtm',
                options={
                    'grafana_url': 'http://grafana.test',
                    'loki_url': 'http://loki.test',
                    'tempo_url': 'http://tempo.test',
                    'prometheus_url': 'http://prom.test',
                },
            ),
        },
        services={
            'checkout-service': ServiceConfig(
                environment='production',
                description='Checkout API',
                backends=[ServiceBackendBindingConfig(backend='local_lgtm', service_selector='checkout-service')],
            ),
            'staging-worker': ServiceConfig(
                environment='staging',
                backends=[ServiceBackendBindingConfig(backend='local_lgtm', service_selector='staging-worker')],
            ),
        },
    )

    async with httpx.AsyncClient(transport=_build_lgtm_mock_transport()) as mock_http:
        server = create_mcp_server(config=config, http_client=mock_http)

        # When
        async with Client(server) as client:
            tools_res = await client.list_tools()
            svc_res = await client.call_tool('list_services', {'environment': 'production'})
            inv_res = await client.call_tool('investigate_window', {'service': 'checkout-service', 'window': '1h'})
            logs_res = await client.call_tool('search_logs', {'service': 'checkout-service', 'window': '1h'})
            err_res = await client.call_tool('list_error_groups', {'service': 'checkout-service', 'window': '1h'})
            met_res = await client.call_tool(
                'query_metrics',
                {'service': 'checkout-service', 'window': '1h', 'metric_kinds': ['error_rate', 'latency_p95']},
            )
            trc_res = await client.call_tool(
                'inspect_trace',
                {'trace_id': '4bf92f3577b34da6a3ce929d0e0e4736'},
            )
            dep_res = await client.call_tool('list_deployments', {'service': 'checkout-service', 'window': '6h'})
            not_found_trc = await client.call_tool('inspect_trace', {'trace_id': 'deadbeefdeadbeefdeadbeefdeadbeef'})

    # Then
    expected_tools = {
        'list_services',
        'investigate_window',
        'search_logs',
        'list_error_groups',
        'query_metrics',
        'inspect_trace',
        'list_deployments',
    }
    registered_names = {tool.name for tool in tools_res.tools}
    assert registered_names == expected_tools
    for tool in tools_res.tools:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False

    assert svc_res.structured_content is not None
    assert svc_res.structured_content['total_services'] == 1
    assert svc_res.structured_content['services'][0]['name'] == 'checkout-service'

    assert inv_res.structured_content is not None
    assert inv_res.structured_content['status'] == 'critical'

    assert logs_res.structured_content is not None
    assert logs_res.structured_content['dropped_noise_count'] == 1
    assert logs_res.structured_content['returned'] == 1

    assert err_res.structured_content is not None
    assert err_res.structured_content['total_groups'] == 1

    assert met_res.structured_content is not None
    assert len(met_res.structured_content['series']) == 2

    assert trc_res.structured_content is not None
    assert trc_res.structured_content['trace']['trace_id'] == '4bf92f3577b34da6a3ce929d0e0e4736'
    assert len(trc_res.structured_content['trace']['correlated_logs']) >= 1

    assert dep_res.structured_content is not None
    assert dep_res.structured_content['total_found'] == 1

    assert not_found_trc.is_error is True


async def test_should_classify_degraded_and_fetch_slow_traces_when_p95_latency_spikes_with_zero_errors() -> None:
    # Given
    def slow_only_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == '/loki/api/v1/query_range':
            return httpx.Response(200, json={'data': {'result': []}})
        if path == '/api/annotations':
            return httpx.Response(200, json=[])
        if path == '/api/v1/query_range':
            query_expr = request.url.params.get('query', '')
            val = '1120.0' if 'histogram_quantile' in query_expr else '0.0'
            return httpx.Response(
                200,
                json={'data': {'result': [{'metric': {}, 'values': [[1781532600, val], [1781532900, val]]}]}},
            )
        if path == '/api/search':
            return httpx.Response(200, json={'traces': [{'traceID': '99887766554433221100aabbccddeeff'}]})
        return httpx.Response(200, json={})

    config = AppConfig(
        backends={'local_lgtm': BackendConfig(type='lgtm')},
        services={'inventory-service': ServiceConfig(backends=[ServiceBackendBindingConfig(backend='local_lgtm')])},
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(slow_only_handler)) as mock_http:
        server = create_mcp_server(config=config, http_client=mock_http)
        from mcp.client import Client

        # When
        async with Client(server) as client:
            res = await client.call_tool('investigate_window', {'service': 'inventory-service', 'window': '15m'})

    # Then
    assert res.structured_content is not None
    assert res.structured_content['status'] == 'degraded'
    assert res.structured_content['error_count'] == 0
    assert res.structured_content['sample_trace_ids'] == ['99887766554433221100aabbccddeeff']
