from datetime import datetime

from pydantic import BaseModel, Field

from rootcause_mcp.common.enums import Severity
from rootcause_mcp.domain.entities.evidence import EvidenceRef


class ErrorGroup(BaseModel):
    fingerprint: str
    service: str
    backend: str
    title: str
    template: str
    count: int = Field(ge=1)
    first_seen: datetime
    last_seen: datetime
    severity: Severity = Severity.ERROR
    release: str | None = None
    sample_message: str
    sample_stacktrace: str | None = None
    sample_trace_id: str | None = None
    evidence: EvidenceRef | None = None
