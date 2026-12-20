from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field

from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.enums import AdapterCapability, MetricKind, Severity
from rootcause_mcp.common.errors import UnsupportedCapabilityError
from rootcause_mcp.domain.entities.alert import AlertItem
from rootcause_mcp.domain.entities.deployment import DeploymentEvent
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.entities.metric import MetricSeries
from rootcause_mcp.domain.entities.trace import TraceSummary


class LogQuery(BaseModel):
    service: str
    service_selector: str
    window: TimeWindow
    min_severity: Severity | None = None
    query_text: str | None = None
    trace_id: str | None = None
    limit: int = Field(default=100, ge=1, le=1000)
    binding_options: dict[str, Any] = Field(default_factory=dict)


class ErrorGroupQuery(BaseModel):
    service: str
    service_selector: str
    window: TimeWindow
    query_text: str | None = None
    limit: int = Field(default=20, ge=1, le=200)
    binding_options: dict[str, Any] = Field(default_factory=dict)


class MetricQuery(BaseModel):
    service: str
    service_selector: str
    window: TimeWindow
    metric_kinds: list[MetricKind] = Field(default_factory=list)
    custom_query: str | None = None
    step_seconds: int | None = None
    binding_options: dict[str, Any] = Field(default_factory=dict)


class DeploymentQuery(BaseModel):
    service: str
    service_selector: str
    window: TimeWindow
    environment: str | None = None
    limit: int = Field(default=20, ge=1, le=200)
    binding_options: dict[str, Any] = Field(default_factory=dict)


class AlertQuery(BaseModel):
    service: str
    service_selector: str
    window: TimeWindow
    only_firing: bool = True
    binding_options: dict[str, Any] = Field(default_factory=dict)


class TelemetryAdapter(ABC):
    def __init__(self, name: str, *, timeout_seconds: float = 8.0) -> None:
        self.__name = name
        self.__timeout_seconds = timeout_seconds

    @property
    def name(self) -> str:
        return self.__name

    @property
    def timeout_seconds(self) -> float:
        return self.__timeout_seconds

    @property
    @abstractmethod
    def backend_type(self) -> str:
        raise NotImplementedError

    @property
    @abstractmethod
    def capabilities(self) -> frozenset[AdapterCapability]:
        raise NotImplementedError

    def supports(self, capability: AdapterCapability) -> bool:
        return capability in self.capabilities

    @abstractmethod
    async def check_connectivity(self) -> bool:
        raise NotImplementedError

    async def query_logs(self, query: LogQuery) -> list[LogEntry]:
        raise UnsupportedCapabilityError(self.name, AdapterCapability.LOGS.value)

    async def query_error_groups(self, query: ErrorGroupQuery) -> list[ErrorGroup]:
        raise UnsupportedCapabilityError(self.name, AdapterCapability.ERRORS.value)

    async def query_metrics(self, query: MetricQuery) -> list[MetricSeries]:
        raise UnsupportedCapabilityError(self.name, AdapterCapability.METRICS.value)

    async def get_trace(self, trace_id: str, *, window: TimeWindow | None = None) -> TraceSummary:
        raise UnsupportedCapabilityError(self.name, AdapterCapability.TRACES.value)

    async def search_trace_ids(
        self,
        service_selector: str,
        window: TimeWindow,
        *,
        min_duration_ms: int | None = None,
        errors_only: bool = False,
        limit: int = 5,
    ) -> list[str]:
        return []

    async def list_deployments(self, query: DeploymentQuery) -> list[DeploymentEvent]:
        raise UnsupportedCapabilityError(self.name, AdapterCapability.DEPLOYMENTS.value)

    async def list_alerts(self, query: AlertQuery) -> list[AlertItem]:
        raise UnsupportedCapabilityError(self.name, AdapterCapability.ALERTS.value)
