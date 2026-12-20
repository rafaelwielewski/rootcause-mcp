import json
from pathlib import Path

import httpx
import pytest
from mcp.client import Client
from mcp.shared.exceptions import MCPError
from mcp.types import TextContent, TextResourceContents
from typer.testing import CliRunner

from rootcause_mcp.common.enums import AdapterCapability, HealthStatus
from rootcause_mcp.common.settings import AppConfig, BackendConfig, ServiceBackendBindingConfig, ServiceConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import LogQuery, TelemetryAdapter
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.services.fan_out_service import FanOutService
from rootcause_mcp.domain.services.log_template_service import LogTemplateService
from rootcause_mcp.domain.usecases.investigate_window import InvestigateWindowInput, InvestigateWindowUsecase
from rootcause_mcp.presentation.cli.main import app
from rootcause_mcp.presentation.mcp.server import create_mcp_server
from tests.adapters.test_registry_and_lgtm import _build_lgtm_mock_transport
from tests.fixtures.stubs import log_entry_stub


class LogsOnlyAdapter(TelemetryAdapter):
    @property
    def backend_type(self) -> str:
        return 'logs_only'

    @property
    def capabilities(self) -> frozenset[AdapterCapability]:
        return frozenset({AdapterCapability.LOGS})

    async def check_connectivity(self) -> bool:
        return True

    async def query_logs(self, query: LogQuery) -> list[LogEntry]:
        return [log_entry_stub(service=query.service, backend=self.name, repeat_count=12)]


async def test_should_expose_read_only_tools_and_execute_investigation_over_in_memory_mcp_protocol() -> None:
    # Given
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
                backends=[ServiceBackendBindingConfig(backend='local_lgtm', service_selector='checkout-service')],
            ),
        },
    )

    async with httpx.AsyncClient(transport=_build_lgtm_mock_transport()) as mock_http:
        server = create_mcp_server(config=config, http_client=mock_http)

        # When
        async with Client(server) as client:
            tools_res = await client.list_tools()
            overview_call = await client.call_tool(
                'investigate_window',
                {'service': 'checkout-service', 'window': '1h'},
            )
            deploys_call = await client.call_tool(
                'list_deployments',
                {'window': '6h'},
            )
            missing_svc_call = await client.call_tool(
                'investigate_window',
                {'service': 'nonexistent-service'},
            )

    # Then
    tools_by_name = {tool.name: tool for tool in tools_res.tools}
    assert {'investigate_window', 'list_deployments'}.issubset(tools_by_name.keys())
    for tool in tools_by_name.values():
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False

    assert overview_call.is_error is not True
    overview_data = overview_call.structured_content
    assert overview_data is not None
    assert overview_data['status'] == 'critical'
    assert overview_data['error_count'] == 1
    assert overview_data['recent_deployments'][0]['version'] == 'v1.4.2'
    assert overview_data['sample_trace_ids'] == ['4bf92f3577b34da6a3ce929d0e0e4736']

    assert deploys_call.is_error is not True
    assert deploys_call.structured_content is not None
    assert deploys_call.structured_content['total_found'] == 1

    assert missing_svc_call.is_error is True


async def test_should_group_errors_from_logs_when_backend_only_supports_logs_capability() -> None:
    # Given
    config = AppConfig(
        backends={'cloud_logs': BackendConfig(type='logs_only')},
        services={'worker': ServiceConfig(backends=[ServiceBackendBindingConfig(backend='cloud_logs')])},
    )
    fan_out = FanOutService(config=config, adapters={'cloud_logs': LogsOnlyAdapter('cloud_logs')})
    sut = InvestigateWindowUsecase(fan_out_service=fan_out, template_service=LogTemplateService())

    # When
    overview = await sut.execute(InvestigateWindowInput(service='worker', window='30m'))

    # Then
    assert overview.status == HealthStatus.CRITICAL
    assert overview.error_count == 12
    assert len(overview.top_errors) == 1


def test_should_report_doctor_failure_when_backend_is_unreachable(tmp_path: Path) -> None:
    # Given
    cfg = tmp_path / 'unreachable.yaml'
    cfg.write_text(
        """
backends:
  dead_lgtm:
    type: lgtm
    timeout_seconds: 0.3
    options:
      grafana_url: http://127.0.0.1:19999
      loki_url: http://127.0.0.1:19998
      tempo_url: http://127.0.0.1:19997
      prometheus_url: http://127.0.0.1:19996
services:
  api:
    backends:
      - backend: dead_lgtm
""",
        encoding='utf-8',
    )
    runner = CliRunner()

    # When
    res = runner.invoke(app, ['doctor', '--config', str(cfg)])

    # Then
    assert res.exit_code == 1
    assert '[FAIL] dead_lgtm' in res.stdout


async def test_should_expose_resources_and_templates_over_in_memory_mcp_protocol() -> None:
    # Given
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
                description='Handles order checkout and payment authorization.',
                owner='payments-team',
                tags=['tier-1', 'checkout'],
                backends=[
                    ServiceBackendBindingConfig(
                        backend='local_lgtm',
                        service_selector='checkout-service',
                        options={'namespace': 'prod'},
                    ),
                ],
            ),
            'storefront-api': ServiceConfig(
                environment='production',
                backends=[ServiceBackendBindingConfig(backend='local_lgtm')],
            ),
        },
    )

    async with httpx.AsyncClient(transport=_build_lgtm_mock_transport()) as mock_http:
        server = create_mcp_server(config=config, http_client=mock_http)

        # When
        async with Client(server) as client:
            resources_res = await client.list_resources()
            templates_res = await client.list_resource_templates()
            catalog_res = await client.read_resource('service://catalog')
            topology_res = await client.read_resource('service://checkout-service/topology')
            storefront_res = await client.read_resource('service://storefront-api/topology')

            with pytest.raises(MCPError):
                await client.read_resource('service://nonexistent-service/topology')

    # Then
    assert [str(r.uri) for r in resources_res.resources] == ['service://catalog']
    assert [t.uri_template for t in templates_res.resource_templates] == ['service://{name}/topology']

    catalog_content = catalog_res.contents[0]
    assert isinstance(catalog_content, TextResourceContents)
    catalog_data = json.loads(catalog_content.text)
    assert catalog_data['total_services'] == 2
    assert {svc['name'] for svc in catalog_data['services']} == {'checkout-service', 'storefront-api'}
    assert catalog_data['backends'][0]['name'] == 'local_lgtm'
    assert catalog_data['backends'][0]['type'] == 'lgtm'

    topology_content = topology_res.contents[0]
    assert isinstance(topology_content, TextResourceContents)
    topology_data = json.loads(topology_content.text)
    assert topology_data['service'] == 'checkout-service'
    assert topology_data['description'] == 'Handles order checkout and payment authorization.'
    assert topology_data['owner'] == 'payments-team'
    assert topology_data['tags'] == ['tier-1', 'checkout']
    assert 'logs' in topology_data['capabilities']
    assert topology_data['bindings'][0]['options'] == {'namespace': 'prod'}

    storefront_content = storefront_res.contents[0]
    assert isinstance(storefront_content, TextResourceContents)
    storefront_data = json.loads(storefront_content.text)
    assert storefront_data['bindings'][0]['service_selector'] == 'storefront-api'
    assert 'metrics' in storefront_data['capabilities']


async def test_should_expose_prompts_over_in_memory_mcp_protocol() -> None:
    # Given
    config = AppConfig(
        backends={'local_lgtm': BackendConfig(type='lgtm')},
        services={'checkout-service': ServiceConfig(backends=[ServiceBackendBindingConfig(backend='local_lgtm')])},
    )

    async with httpx.AsyncClient(transport=_build_lgtm_mock_transport()) as mock_http:
        server = create_mcp_server(config=config, http_client=mock_http)

        # When
        async with Client(server) as client:
            prompts_res = await client.list_prompts()
            incident_prompt = await client.get_prompt(
                'investigate_incident',
                {'service': 'checkout-service', 'window': '45m'},
            )
            post_deploy_prompt = await client.get_prompt(
                'check_post_deploy',
                {'service': 'checkout-service'},
            )
            latency_prompt = await client.get_prompt(
                'diagnose_latency_spike',
                {'service': 'storefront-api', 'window': '15m'},
            )

    # Then
    prompt_names = {p.name for p in prompts_res.prompts}
    assert prompt_names == {'investigate_incident', 'check_post_deploy', 'diagnose_latency_spike'}

    incident_text = incident_prompt.messages[0].content
    assert isinstance(incident_text, TextContent)
    assert 'checkout-service' in incident_text.text
    assert '45m' in incident_text.text
    assert 'investigate_window' in incident_text.text

    post_deploy_text = post_deploy_prompt.messages[0].content
    assert isinstance(post_deploy_text, TextContent)
    assert 'list_deployments' in post_deploy_text.text
    assert 'checkout-service' in post_deploy_text.text

    latency_text = latency_prompt.messages[0].content
    assert isinstance(latency_text, TextContent)
    assert 'storefront-api' in latency_text.text
    assert 'inspect_trace' in latency_text.text


async def test_should_run_custom_plugin_adapter_through_mcp_server() -> None:
    # Given
    config = AppConfig(
        backends={'custom_logs': BackendConfig(type='logs_only')},
        services={'worker': ServiceConfig(backends=[ServiceBackendBindingConfig(backend='custom_logs')])},
    )

    def _build_logs_only(name: str, _cfg: BackendConfig, _client: httpx.AsyncClient) -> TelemetryAdapter:
        return LogsOnlyAdapter(name)

    async with httpx.AsyncClient() as mock_http:
        server = create_mcp_server(
            config=config,
            http_client=mock_http,
            extra_builders={'logs_only': _build_logs_only},
        )

        # When
        async with Client(server) as client:
            catalog_res = await client.read_resource('service://catalog')
            logs_res = await client.call_tool('search_logs', {'service': 'worker', 'window': '30m'})

    # Then
    catalog_content = catalog_res.contents[0]
    assert isinstance(catalog_content, TextResourceContents)
    catalog_data = json.loads(catalog_content.text)
    assert catalog_data['backends'] == [
        {'name': 'custom_logs', 'type': 'logs_only', 'capabilities': ['logs'], 'timeout_seconds': 8.0},
    ]

    assert logs_res.is_error is not True
    assert logs_res.structured_content is not None
    assert logs_res.structured_content['total_matched'] == 1
