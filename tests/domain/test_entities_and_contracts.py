from datetime import datetime, timedelta, UTC
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.enums import AdapterCapability
from rootcause_mcp.common.errors import UnsupportedCapabilityError
from rootcause_mcp.domain.contracts.telemetry_adapter import (
    AlertQuery,
    DeploymentQuery,
    ErrorGroupQuery,
    LogQuery,
    MetricQuery,
    TelemetryAdapter,
)
from rootcause_mcp.domain.contracts.usecase import InputData, OutputData, Usecase
from rootcause_mcp.domain.entities.deployment import DeploymentEvent
from rootcause_mcp.domain.entities.metric import BaselineComparison
from rootcause_mcp.presentation.cli.main import app
from tests.fixtures.stubs import (
    alert_item_stub,
    deployment_event_stub,
    error_group_stub,
    log_entry_stub,
    metric_series_stub,
    service_descriptor_stub,
    trace_summary_stub,
    window_overview_stub,
)


class DeploymentsOnlyDummyAdapter(TelemetryAdapter):
    @property
    def backend_type(self) -> str:
        return 'dummy_deployments'

    @property
    def capabilities(self) -> frozenset[AdapterCapability]:
        return frozenset({AdapterCapability.DEPLOYMENTS})

    async def check_connectivity(self) -> bool:
        return True

    async def list_deployments(self, query: DeploymentQuery) -> list[DeploymentEvent]:
        return [deployment_event_stub(service=query.service, backend=self.name)]


class EchoInput(InputData):
    service: str


class EchoOutput(OutputData):
    message: str


class EchoUsecase(Usecase):
    async def execute(self, data: EchoInput) -> EchoOutput:
        return EchoOutput(message=f'checked:{data.service}')


def test_should_construct_all_domain_entities_and_compute_metric_baselines() -> None:
    # Given / When
    log_item = log_entry_stub()
    error_group = error_group_stub()
    metric_series = metric_series_stub()
    trace_summary = trace_summary_stub()
    deployment = deployment_event_stub()
    alert = alert_item_stub()
    service = service_descriptor_stub()
    overview = window_overview_stub()
    zero_baseline = BaselineComparison.compute(previous_avg=0.0, current_avg=0.0)
    from_zero_baseline = BaselineComparison.compute(previous_avg=0.0, current_avg=5.0)

    # Then
    assert log_item.attributes == {}
    assert error_group.count == 14
    assert metric_series.baseline is not None
    assert metric_series.baseline.delta_pct == 1600.0
    assert zero_baseline.delta_pct is None
    assert from_zero_baseline.delta_pct == 100.0
    assert trace_summary.error_count == 1
    assert deployment.version == 'v1.4.2'
    assert alert.threshold == 0.05
    assert AdapterCapability.LOGS in service.capabilities
    assert overview.error_count == 14


async def test_should_support_declared_capability_and_raise_unsupported_for_others() -> None:
    # Given
    adapter = DeploymentsOnlyDummyAdapter('deploy-feed', timeout_seconds=4.0)
    now = datetime(2026, 6, 15, 15, 0, 0, tzinfo=UTC)
    window = TimeWindow(start=now - timedelta(hours=1), end=now)

    # When
    healthy = await adapter.check_connectivity()
    deployments = await adapter.list_deployments(
        DeploymentQuery(service='checkout-service', service_selector='checkout-service', window=window),
    )

    # Then
    assert healthy is True
    assert adapter.name == 'deploy-feed'
    assert adapter.timeout_seconds == 4.0
    assert adapter.backend_type == 'dummy_deployments'
    assert adapter.supports(AdapterCapability.DEPLOYMENTS) is True
    assert adapter.supports(AdapterCapability.LOGS) is False
    assert len(deployments) == 1

    with pytest.raises(UnsupportedCapabilityError, match='logs'):
        await adapter.query_logs(LogQuery(service='s', service_selector='s', window=window))
    with pytest.raises(UnsupportedCapabilityError, match='errors'):
        await adapter.query_error_groups(ErrorGroupQuery(service='s', service_selector='s', window=window))
    with pytest.raises(UnsupportedCapabilityError, match='metrics'):
        await adapter.query_metrics(MetricQuery(service='s', service_selector='s', window=window))
    with pytest.raises(UnsupportedCapabilityError, match='traces'):
        await adapter.get_trace('trace-1', window=window)
    with pytest.raises(UnsupportedCapabilityError, match='alerts'):
        await adapter.list_alerts(AlertQuery(service='s', service_selector='s', window=window))


async def test_should_execute_async_usecase_contract() -> None:
    # Given
    sut = EchoUsecase()

    # When
    result = await sut.execute(EchoInput(service='inventory-service'))

    # Then
    assert result.message == 'checked:inventory-service'


def test_should_validate_config_and_show_version_via_cli(tmp_path: Path) -> None:
    # Given
    runner = CliRunner()
    valid_config = Path('config.example.yaml') if Path('config.example.yaml').exists() else tmp_path / 'cfg.yaml'
    missing_config = tmp_path / 'missing.yaml'

    # When
    version_res = runner.invoke(app, ['--version'])
    help_res = runner.invoke(app, ['--help'])
    valid_res = runner.invoke(app, ['validate-config', '--config', str(valid_config)])
    invalid_res = runner.invoke(app, ['validate-config', '--config', str(missing_config)])

    # Then
    assert version_res.exit_code == 0
    assert 'rootcause-mcp 0.1.0' in version_res.stdout
    assert help_res.exit_code == 0
    assert 'validate-config' in help_res.stdout
    assert valid_res.exit_code == 0
    assert 'Configuration valid' in valid_res.stdout
    assert invalid_res.exit_code == 1
