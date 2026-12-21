import os
import re
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from rootcause_mcp.common.enums import Severity
from rootcause_mcp.common.errors import ConfigurationError

ENV_PLACEHOLDER_PATTERN = re.compile(r'\$\{(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?::-(?P<default>[^}]*))?\}')


def interpolate_env_values(node: Any, env: Mapping[str, str]) -> Any:
    if isinstance(node, str):

        def _replace(match: re.Match[str]) -> str:
            var_name = match.group('name')
            default_value = match.group('default')
            if var_name in env and env[var_name] != '':
                return env[var_name]
            if default_value is not None:
                return default_value
            raise ConfigurationError(f"Required environment variable '{var_name}' is not set.")

        return ENV_PLACEHOLDER_PATTERN.sub(_replace, node)

    if isinstance(node, list):
        return [interpolate_env_values(item, env) for item in node]

    if isinstance(node, dict):
        return {key: interpolate_env_values(val, env) for key, val in node.items()}

    return node


class BackendConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')

    type: str = Field(min_length=1)
    timeout_seconds: float = Field(default=8.0, gt=0.0, le=120.0)
    options: dict[str, Any] = Field(default_factory=dict)


class ServiceBackendBindingConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')

    backend: str = Field(min_length=1)
    service_selector: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)


class ServiceConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')

    environment: str | None = None
    description: str = ''
    owner: str | None = None
    repository: str | None = None
    tags: list[str] = Field(default_factory=list)
    backends: list[ServiceBackendBindingConfig] = Field(min_length=1)


class NoiseFilterConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')

    min_severity: Severity = Severity.INFO
    drop_patterns: list[str] = Field(
        default_factory=lambda: [
            r'GET /health',
            r'GET /readyz',
            r'GET /metrics',
        ],
    )
    redact_patterns: list[str] = Field(
        default_factory=lambda: [
            r'(?i)(authorization:\s*bearer\s+)[A-Za-z0-9._\-]+',
            r'(?i)(api[_-]?key\s*[=:]\s*)[^\s,;]+',
            r"""(?i)(['"](?:authorization|proxy-authorization|cookie|set-cookie|x-api-key|x-auth-token)['"]\s*:\s*['"])[^'"]+""",
        ],
    )
    deduplicate_templates: bool = True

    @field_validator('drop_patterns', 'redact_patterns')
    @classmethod
    def _validate_regex_list(cls, patterns: list[str]) -> list[str]:
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"Invalid regular expression '{pattern}': {exc}") from exc
        return patterns


class ResponseBudgetConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')

    max_items: int = Field(default=25, ge=1, le=500)
    max_characters: int = Field(default=12000, ge=500, le=200000)
    max_stacktrace_lines: int = Field(default=12, ge=1, le=100)
    max_message_length: int = Field(default=400, ge=50, le=5000)


class RemoteAuthConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')

    mode: Literal['none', 'static_bearer', 'oauth_introspection', 'jwt_jwks'] = 'none'
    issuer_url: str | None = None
    resource_server_url: str | None = None
    required_scopes: list[str] = Field(default_factory=lambda: ['rootcause:read'])
    validate_token_resource: bool = True
    bearer_tokens: list[str] = Field(default_factory=list)
    introspection_url: str | None = None
    client_id: str | None = None
    client_secret: str | None = None
    cache_ttl_seconds: int = Field(default=60, ge=0, le=3600)
    jwks_url: str | None = None
    audience: str | None = None
    algorithms: list[str] = Field(default_factory=lambda: ['RS256', 'ES256'])
    allowed_hosts: list[str] = Field(default_factory=list)
    allowed_origins: list[str] = Field(default_factory=list)


class AppConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')

    version: int = Field(default=1)
    default_environment: str = Field(default='production', min_length=1)
    backends: dict[str, BackendConfig] = Field(min_length=1)
    services: dict[str, ServiceConfig] = Field(min_length=1)
    noise_filter: NoiseFilterConfig = Field(default_factory=NoiseFilterConfig)
    response_budget: ResponseBudgetConfig = Field(default_factory=ResponseBudgetConfig)
    auth: RemoteAuthConfig = Field(default_factory=RemoteAuthConfig)

    @model_validator(mode='after')
    def _validate_service_backend_references(self) -> 'AppConfig':
        for service_name, service in self.services.items():
            for binding in service.backends:
                if binding.backend not in self.backends:
                    raise ValueError(
                        f"Service '{service_name}' references unknown backend '{binding.backend}'.",
                    )
        return self


class RuntimeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', extra='ignore', populate_by_name=True)

    config_path: Path = Field(default=Path('rootcause.yaml'), validation_alias='ROOTCAUSE_CONFIG')
    log_level: str = Field(default='WARNING', validation_alias='ROOTCAUSE_LOG_LEVEL')
    eval_model: str = Field(default='claude-sonnet-5-5', validation_alias='EVAL_MODEL')


@lru_cache
def get_runtime_settings() -> RuntimeSettings:
    return RuntimeSettings()


def load_app_config(
    path: Path | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> AppConfig:
    resolved_path = Path(path) if path is not None else get_runtime_settings().config_path
    if not resolved_path.is_file():
        raise ConfigurationError(f"Configuration file '{resolved_path}' was not found.")

    try:
        raw_data = yaml.safe_load(resolved_path.read_text(encoding='utf-8'))
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"Failed to parse YAML configuration '{resolved_path}': {exc}") from exc

    if not isinstance(raw_data, dict):
        raise ConfigurationError(f"Configuration file '{resolved_path}' must contain a top-level YAML mapping.")

    interpolated = interpolate_env_values(raw_data, env if env is not None else os.environ)
    try:
        return AppConfig.model_validate(interpolated)
    except Exception as exc:
        if isinstance(exc, ConfigurationError):
            raise
        raise ConfigurationError(f"Invalid configuration in '{resolved_path}': {exc}") from exc
