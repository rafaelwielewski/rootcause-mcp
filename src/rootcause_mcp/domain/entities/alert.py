from datetime import datetime

from pydantic import BaseModel

from rootcause_mcp.common.enums import AlertState, Severity
from rootcause_mcp.domain.entities.evidence import EvidenceRef


class AlertItem(BaseModel):
    alert_id: str
    name: str
    service: str
    backend: str
    state: AlertState
    severity: Severity = Severity.WARNING
    triggered_at: datetime | None = None
    summary: str | None = None
    metric_name: str | None = None
    threshold: float | None = None
    current_value: float | None = None
    evidence: EvidenceRef | None = None
