from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from rootcause_mcp.common.enums import Severity
from rootcause_mcp.domain.entities.evidence import EvidenceRef


class LogEntry(BaseModel):
    timestamp: datetime
    service: str
    backend: str
    severity: Severity = Severity.INFO
    message: str = Field(min_length=1)
    trace_id: str | None = None
    span_id: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    template: str | None = None
    repeat_count: int = Field(default=1, ge=1)
    evidence: EvidenceRef | None = None
