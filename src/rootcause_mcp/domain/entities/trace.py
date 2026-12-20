from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from rootcause_mcp.common.enums import SpanStatus
from rootcause_mcp.domain.entities.evidence import EvidenceRef
from rootcause_mcp.domain.entities.log_entry import LogEntry


class SpanNode(BaseModel):
    span_id: str
    parent_span_id: str | None = None
    service: str
    operation: str
    start_time: datetime
    duration_ms: float = Field(ge=0.0)
    status: SpanStatus = SpanStatus.UNSET
    error_message: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class BottleneckSpan(BaseModel):
    span_id: str
    service: str
    operation: str
    duration_ms: float = Field(ge=0.0)
    share_of_trace_pct: float = Field(ge=0.0, le=100.0)
    is_error: bool = False
    error_message: str | None = None


class TraceSummary(BaseModel):
    trace_id: str
    backend: str
    root_service: str
    root_operation: str
    start_time: datetime
    duration_ms: float = Field(ge=0.0)
    span_count: int = Field(ge=1)
    error_count: int = Field(ge=0)
    services_involved: list[str] = Field(default_factory=list)
    bottlenecks: list[BottleneckSpan] = Field(default_factory=list)
    spans: list[SpanNode] = Field(default_factory=list)
    correlated_logs: list[LogEntry] = Field(default_factory=list)
    evidence: EvidenceRef | None = None
