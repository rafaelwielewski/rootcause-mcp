from datetime import datetime

from pydantic import BaseModel, ConfigDict

from rootcause_mcp.common.enums import AdapterCapability


class EvidenceRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    backend: str
    timestamp: datetime | None = None
    evidence_id: str | None = None
    deep_link: str | None = None
    query_hint: str | None = None


class BackendWarning(BaseModel):
    model_config = ConfigDict(frozen=True)

    backend: str
    capability: AdapterCapability
    error_type: str
    message: str
