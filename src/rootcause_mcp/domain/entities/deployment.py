from datetime import datetime

from pydantic import BaseModel

from rootcause_mcp.domain.entities.evidence import EvidenceRef


class DeploymentEvent(BaseModel):
    deployment_id: str
    service: str
    backend: str
    version: str
    deployed_at: datetime
    environment: str | None = None
    actor: str | None = None
    commit_sha: str | None = None
    summary: str | None = None
    evidence: EvidenceRef | None = None
