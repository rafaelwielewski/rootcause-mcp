from typing import Any

from pydantic import BaseModel, Field

from rootcause_mcp.common.enums import AdapterCapability


class BackendBinding(BaseModel):
    backend: str
    backend_type: str
    service_selector: str
    capabilities: list[AdapterCapability] = Field(default_factory=list)
    options: dict[str, Any] = Field(default_factory=dict)


class ServiceDescriptor(BaseModel):
    name: str
    environment: str
    description: str = ''
    owner: str | None = None
    repository: str | None = None
    tags: list[str] = Field(default_factory=list)
    backends: list[BackendBinding] = Field(default_factory=list)
    capabilities: list[AdapterCapability] = Field(default_factory=list)
