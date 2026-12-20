from datetime import datetime

from pydantic import BaseModel, Field

from rootcause_mcp.common.enums import HealthStatus
from rootcause_mcp.domain.entities.alert import AlertItem
from rootcause_mcp.domain.entities.deployment import DeploymentEvent
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.entities.evidence import BackendWarning
from rootcause_mcp.domain.entities.metric import MetricSeries


class WindowOverview(BaseModel):
    service: str
    environment: str
    window_start: datetime
    window_end: datetime
    status: HealthStatus
    headline: str
    error_count: int = Field(default=0, ge=0)
    top_errors: list[ErrorGroup] = Field(default_factory=list)
    key_metrics: list[MetricSeries] = Field(default_factory=list)
    recent_deployments: list[DeploymentEvent] = Field(default_factory=list)
    active_alerts: list[AlertItem] = Field(default_factory=list)
    sample_trace_ids: list[str] = Field(default_factory=list)
    backends_queried: list[str] = Field(default_factory=list)
    warnings: list[BackendWarning] = Field(default_factory=list)
    truncated: bool = False
