import re
from datetime import datetime, UTC
from typing import Any

import httpx

from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError
from rootcause_mcp.domain.contracts.telemetry_adapter import DeploymentQuery
from rootcause_mcp.domain.entities.deployment import DeploymentEvent
from rootcause_mcp.domain.entities.evidence import EvidenceRef

VERSION_REGEX = re.compile(r'\b(v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)\b')
COMMIT_REGEX = re.compile(r'\bcommit[\s:=]+([0-9a-fA-F]{7,40})\b', re.IGNORECASE)


def _extract_prefixed_tag(tags: list[str], prefix: str) -> str | None:
    needle = f'{prefix}:'
    for tag in tags:
        if tag.lower().startswith(needle):
            return tag[len(needle) :].strip()
    return None


class GrafanaClient:
    def __init__(
        self,
        *,
        backend_name: str,
        base_url: str,
        http_client: httpx.AsyncClient,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.__backend_name = backend_name
        self.__base_url = base_url.rstrip('/')
        self.__http_client = http_client
        self.__headers = headers or {}

    async def check_connectivity(self) -> bool:
        response = await self.__http_client.get(f'{self.__base_url}/api/health', headers=self.__headers)
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(self.__backend_name, f'Grafana returned HTTP {response.status_code}.')
        return response.status_code == 200

    async def list_deployments(self, query: DeploymentQuery) -> list[DeploymentEvent]:
        from_ms = int(query.window.start.timestamp() * 1000)
        to_ms = int(query.window.end.timestamp() * 1000)
        params: list[tuple[str, str]] = [
            ('from', str(from_ms)),
            ('to', str(to_ms)),
            ('tags', 'deployment'),
            ('tags', f'service:{query.service_selector}'),
            ('limit', str(query.limit)),
        ]
        response = await self.__http_client.get(
            f'{self.__base_url}/api/annotations',
            params=params,
            headers=self.__headers,
        )
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(self.__backend_name, f'Grafana returned HTTP {response.status_code}.')
        if response.status_code >= 400:
            raise AdapterQueryError(
                self.__backend_name,
                f'Grafana annotations query failed with HTTP {response.status_code}: {response.text[:200]}',
            )

        rows: list[dict[str, Any]] = response.json()
        events: list[DeploymentEvent] = []
        for item in rows:
            parsed = self.__parse_annotation(query=query, item=item)
            if query.environment and parsed.environment and parsed.environment.lower() != query.environment.lower():
                continue
            events.append(parsed)

        events.sort(key=lambda d: d.deployed_at, reverse=True)
        return events[: query.limit]

    def __parse_annotation(self, *, query: DeploymentQuery, item: dict[str, Any]) -> DeploymentEvent:
        ann_id = str(item.get('id', 'unknown'))
        ts_ms = int(item.get('time', 0))
        deployed_at = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC)
        tags = [str(t) for t in (item.get('tags') or [])]
        text = str(item.get('text') or '').strip()

        version = _extract_prefixed_tag(tags, 'version')
        if not version:
            ver_match = VERSION_REGEX.search(text)
            version = ver_match.group(1) if ver_match else 'unknown'

        commit_sha = _extract_prefixed_tag(tags, 'commit')
        if not commit_sha:
            commit_match = COMMIT_REGEX.search(text)
            commit_sha = commit_match.group(1) if commit_match else None

        env_name = _extract_prefixed_tag(tags, 'env') or _extract_prefixed_tag(tags, 'environment') or query.environment
        actor = _extract_prefixed_tag(tags, 'actor') or (str(item['login']) if item.get('login') else None)

        evidence = EvidenceRef(
            backend=self.__backend_name,
            timestamp=deployed_at,
            evidence_id=f'annotation:{ann_id}',
            deep_link=f'{self.__base_url}/?from={ts_ms - 300000}&to={ts_ms + 300000}',
            query_hint=f'tags=deployment,service:{query.service_selector}',
        )

        return DeploymentEvent(
            deployment_id=ann_id,
            service=query.service,
            backend=self.__backend_name,
            version=version,
            deployed_at=deployed_at,
            environment=env_name,
            actor=actor,
            commit_sha=commit_sha,
            summary=text or f'Deployment {version}',
            evidence=evidence,
        )
