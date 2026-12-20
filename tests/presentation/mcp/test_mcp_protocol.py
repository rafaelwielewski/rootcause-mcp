from pathlib import Path

import httpx
from mcp.client import Client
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
