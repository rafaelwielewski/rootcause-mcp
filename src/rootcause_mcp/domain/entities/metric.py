from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from rootcause_mcp.common.enums import MetricKind
from rootcause_mcp.domain.entities.evidence import EvidenceRef


class MetricPoint(BaseModel):
    model_config = ConfigDict(frozen=True)

    timestamp: datetime
    value: float


class BaselineComparison(BaseModel):
    model_config = ConfigDict(frozen=True)

    previous_avg: float
    current_avg: float
    delta_pct: float | None = None

    @classmethod
    def compute(cls, previous_avg: float, current_avg: float) -> 'BaselineComparison':
        if previous_avg == 0.0:
            delta_pct = None if current_avg == 0.0 else 100.0
        else:
            delta_pct = round(((current_avg - previous_avg) / abs(previous_avg)) * 100.0, 2)
        return cls(
            previous_avg=round(previous_avg, 4),
            current_avg=round(current_avg, 4),
            delta_pct=delta_pct,
        )


class MetricSeries(BaseModel):
    service: str
    backend: str
    metric_kind: MetricKind
    metric_name: str
    unit: str = ''
    points: list[MetricPoint] = Field(default_factory=list)
    summary_avg: float | None = None
    summary_max: float | None = None
    summary_latest: float | None = None
    baseline: BaselineComparison | None = None
    evidence: EvidenceRef | None = None
