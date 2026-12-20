import asyncio

import httpx
import pytest

from rootcause_mcp.common.enums import AdapterCapability
from rootcause_mcp.common.errors import AdapterQueryError, ServiceNotFoundError
from rootcause_mcp.common.settings import AppConfig, BackendConfig, ServiceBackendBindingConfig, ServiceConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import DeploymentQuery, TelemetryAdapter
from rootcause_mcp.domain.entities.deployment import DeploymentEvent
from rootcause_mcp.domain.services.fan_out_service import FanOutService
from tests.fixtures.stubs import deployment_event_stub


class FastAdapter(TelemetryAdapter):
    @property
    def backend_type(self) -> str:
        return 'fast'

    @property
    def capabilities(self) -> frozenset[AdapterCapability]:
        return frozenset({AdapterCapability.DEPLOYMENTS})

    async def check_connectivity(self) -> bool:
        return True

    async def list_deployments(self, query: DeploymentQuery) -> list[DeploymentEvent]:
        return [deployment_event_stub(service=query.service, backend=self.name, deployment_id='d-fast')]


class SlowTimeoutAdapter(TelemetryAdapter):
    @property
    def backend_type(self) -> str:
        return 'slow'

    @property
    def capabilities(self) -> frozenset[AdapterCapability]:
        return frozenset({AdapterCapability.DEPLOYMENTS})

    async def check_connectivity(self) -> bool:
        return False

    async def list_deployments(self, query: DeploymentQuery) -> list[DeploymentEvent]:
        await asyncio.sleep(1.0)
        return []


class FailingAdapter(TelemetryAdapter):
    def __init__(self, name: str, *, raise_httpx_timeout: bool = False) -> None:
        super().__init__(name, timeout_seconds=2.0)
        self.__raise_httpx_timeout = raise_httpx_timeout

    @property
    def backend_type(self) -> str:
        return 'failing'

    @property
    def capabilities(self) -> frozenset[AdapterCapability]:
        return frozenset({AdapterCapability.DEPLOYMENTS})

    async def check_connectivity(self) -> bool:
        return False

    async def list_deployments(self, query: DeploymentQuery) -> list[DeploymentEvent]:
        if self.__raise_httpx_timeout:
            raise httpx.ReadTimeout('socket read timed out')
        raise AdapterQueryError(self.name, 'HTTP 503 upstream unavailable')


async def test_should_return_healthy_backend_items_and_record_warnings_when_peer_backends_fail() -> None:
    # Given
    config = AppConfig(
        backends={
            'b_fast': BackendConfig(type='fast'),
            'b_slow': BackendConfig(type='slow', timeout_seconds=0.05),
            'b_err': BackendConfig(type='failing'),
            'b_httpx_to': BackendConfig(type='failing'),
        },
        services={
            'checkout-service': ServiceConfig(
                backends=[
                    ServiceBackendBindingConfig(backend='b_fast'),
                    ServiceBackendBindingConfig(backend='b_slow'),
                    ServiceBackendBindingConfig(backend='b_err'),
                    ServiceBackendBindingConfig(backend='b_httpx_to'),
                ],
            ),
        },
    )
    adapters: dict[str, TelemetryAdapter] = {
        'b_fast': FastAdapter('b_fast', timeout_seconds=2.0),
        'b_slow': SlowTimeoutAdapter('b_slow', timeout_seconds=0.05),
        'b_err': FailingAdapter('b_err'),
        'b_httpx_to': FailingAdapter('b_httpx_to', raise_httpx_timeout=True),
    }
    sut = FanOutService(config=config, adapters=adapters)

    # When
    from rootcause_mcp.common.dates import parse_time_window

    window = parse_time_window('1h')
    result = await sut.query_service(
        'checkout-service',
        AdapterCapability.DEPLOYMENTS,
        lambda adapter, binding: adapter.list_deployments(
            DeploymentQuery(service='checkout-service', service_selector='checkout-service', window=window),
        ),
    )
    unsupported_result = await sut.query_service(
        'checkout-service',
        AdapterCapability.ALERTS,
        lambda adapter, binding: asyncio.sleep(0, result=[]),
    )

    # Then
    assert len(result.items) == 1
    assert result.items[0].backend == 'b_fast'
    assert set(result.backends_queried) == {'b_fast', 'b_slow', 'b_err', 'b_httpx_to'}
    assert len(result.warnings) == 3
    assert unsupported_result.items == []
    assert unsupported_result.backends_queried == []

    with pytest.raises(ServiceNotFoundError):
        sut.get_service_config('unknown-svc')
