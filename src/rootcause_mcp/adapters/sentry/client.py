import asyncio
from datetime import datetime, UTC
from typing import Any
from urllib.parse import quote

import httpx

from rootcause_mcp.common.dates import parse_timestamp
from rootcause_mcp.common.enums import Severity
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError
from rootcause_mcp.domain.contracts.telemetry_adapter import DeploymentQuery, ErrorGroupQuery
from rootcause_mcp.domain.entities.deployment import DeploymentEvent
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.entities.evidence import EvidenceRef
from rootcause_mcp.domain.services.log_template_service import LogTemplateService


def _format_rfc3339(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat().replace('+00:00', 'Z')


def _extract_release_version(raw_release: Any) -> str | None:
    if isinstance(raw_release, str) and raw_release.strip():
        return raw_release.strip()
    if isinstance(raw_release, dict):
        version = raw_release.get('version') or raw_release.get('shortVersion')
        if isinstance(version, str) and version.strip():
            return version.strip()
    return None


def _extract_stacktrace_from_event(event: dict[str, Any]) -> str | None:
    entries = event.get('entries')
    if not isinstance(entries, list):
        return None
    lines: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get('type') != 'exception':
            continue
        values = (entry.get('data') or {}).get('values') or []
        for exc_val in values:
            if not isinstance(exc_val, dict):
                continue
            exc_type = exc_val.get('type') or 'Exception'
            exc_msg = exc_val.get('value') or ''
            lines.append(f'{exc_type}: {exc_msg}'.rstrip(': '))
            frames = ((exc_val.get('stacktrace') or {}).get('frames')) or []
            for frame in frames:
                if not isinstance(frame, dict):
                    continue
                filename = frame.get('filename') or frame.get('absPath') or '<unknown>'
                lineno = frame.get('lineNo')
                func = frame.get('function') or '<module>'
                loc = f'File "{filename}", line {lineno}, in {func}' if lineno is not None else f'File "{filename}", in {func}'
                lines.append(f'  {loc}')
    return '\n'.join(lines) if lines else None


def _extract_trace_id_from_event(event: dict[str, Any]) -> str | None:
    contexts = event.get('contexts')
    if isinstance(contexts, dict):
        trace_ctx = contexts.get('trace')
        if isinstance(trace_ctx, dict):
            trace_id = trace_ctx.get('trace_id')
            if isinstance(trace_id, str) and trace_id.strip():
                return trace_id.strip().lower()

    tags = event.get('tags')
    if isinstance(tags, list):
        for tag in tags:
            if isinstance(tag, dict) and str(tag.get('key', '')).lower() in ('trace', 'trace_id'):
                val = tag.get('value')
                if isinstance(val, str) and val.strip():
                    return val.strip().lower()
    return None


class SentryClient:
    def __init__(
        self,
        *,
        backend_name: str,
        organization: str,
        base_url: str,
        auth_token: str,
        http_client: httpx.AsyncClient,
        template_service: LogTemplateService,
        default_environment: str | None = None,
        enrich_top_issues: int = 3,
    ) -> None:
        self.__backend_name = backend_name
        self.__organization = organization.strip()
        self.__base_url = base_url.rstrip('/')
        self.__headers = {'Authorization': f'Bearer {auth_token.strip()}'}
        self.__http_client = http_client
        self.__template_service = template_service
        self.__default_environment = default_environment
        self.__enrich_top_issues = max(0, enrich_top_issues)

    async def check_connectivity(self) -> bool:
        org = quote(self.__organization, safe='')
        response = await self.__http_client.get(
            f'{self.__base_url}/api/0/organizations/{org}/',
            headers=self.__headers,
        )
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(
                self.__backend_name,
                f"Sentry returned HTTP {response.status_code} for organization '{self.__organization}'.",
            )
        return response.status_code == 200

    async def __fetch_latest_event(self, issue_id: str) -> dict[str, Any] | None:
        org = quote(self.__organization, safe='')
        iid = quote(issue_id, safe='')
        try:
            response = await self.__http_client.get(
                f'{self.__base_url}/api/0/organizations/{org}/issues/{iid}/events/latest/',
                headers=self.__headers,
            )
            if response.status_code == 200:
                payload = response.json()
                return payload if isinstance(payload, dict) else None
        except Exception:
            return None
        return None

    async def query_error_groups(self, query: ErrorGroupQuery) -> list[ErrorGroup]:
        opts = query.binding_options
        project = str(opts.get('project') or query.service_selector).strip()
        environment = opts.get('environment', self.__default_environment)

        base_query = str(opts.get('query', 'is:unresolved')).strip()
        search_query = f'{base_query} {query.query_text.strip()}'.strip() if query.query_text else base_query

        params: dict[str, str | int] = {
            'start': _format_rfc3339(query.window.start),
            'end': _format_rfc3339(query.window.end),
            'sort': 'freq',
            'limit': min(query.limit, 100),
        }
        if search_query:
            params['query'] = search_query
        if isinstance(environment, str) and environment.strip():
            params['environment'] = environment.strip()

        org = quote(self.__organization, safe='')
        proj = quote(project, safe='')
        response = await self.__http_client.get(
            f'{self.__base_url}/api/0/projects/{org}/{proj}/issues/',
            params=params,
            headers=self.__headers,
        )
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(self.__backend_name, f'Sentry issues query returned HTTP {response.status_code}.')
        if response.status_code >= 400:
            raise AdapterQueryError(
                self.__backend_name,
                f'Sentry issues query failed with HTTP {response.status_code}: {response.text[:200]}',
            )

        raw_issues = response.json()
        if not isinstance(raw_issues, list):
            return []

        issue_dicts = [item for item in raw_issues if isinstance(item, dict)][: query.limit]
        enrich_ids = [str(item['id']) for item in issue_dicts[: self.__enrich_top_issues] if item.get('id')]
        enriched_map: dict[str, dict[str, Any]] = {}
        if enrich_ids:
            event_results = await asyncio.gather(*(self.__fetch_latest_event(iid) for iid in enrich_ids))
            for iid, event_data in zip(enrich_ids, event_results, strict=True):
                if event_data is not None:
                    enriched_map[iid] = event_data

        groups: list[ErrorGroup] = []
        for issue in issue_dicts:
            issue_id = str(issue.get('id') or '')
            short_id = str(issue.get('shortId') or issue_id or 'sentry-issue')
            event_data = enriched_map.get(issue_id)

            metadata = issue.get('metadata') if isinstance(issue.get('metadata'), dict) else {}
            exc_type = str(metadata.get('type') or '').strip()
            exc_value = str(metadata.get('value') or '').strip()
            title = str(issue.get('title') or '').strip()
            if not title:
                title = f'{exc_type}: {exc_value}'.strip(': ') or short_id

            if exc_type and exc_value:
                sample_message = f'{exc_type}: {exc_value}'
            else:
                sample_message = title

            culprit = str(issue.get('culprit') or '').strip()
            if culprit and culprit not in sample_message:
                sample_message = f'{sample_message} ({culprit})'

            count_raw = issue.get('count', 1)
            try:
                count = max(1, int(count_raw))
            except (TypeError, ValueError):
                count = 1

            first_seen = parse_timestamp(issue['firstSeen']) if issue.get('firstSeen') else query.window.start
            last_seen = parse_timestamp(issue['lastSeen']) if issue.get('lastSeen') else query.window.end
            severity = Severity.from_raw(str(issue.get('level') or 'error'), default=Severity.ERROR)

            release = _extract_release_version(issue.get('lastRelease')) or _extract_release_version(issue.get('firstRelease'))
            stacktrace: str | None = None
            trace_id: str | None = None
            if event_data is not None:
                stacktrace = _extract_stacktrace_from_event(event_data)
                trace_id = _extract_trace_id_from_event(event_data)
                if release is None:
                    release = _extract_release_version(event_data.get('release'))
            if trace_id is None:
                trace_id = self.__template_service.extract_trace_id(sample_message)

            permalink = str(issue['permalink']) if issue.get('permalink') else None
            groups.append(
                ErrorGroup(
                    fingerprint=short_id,
                    service=query.service,
                    backend=self.__backend_name,
                    title=title[:140],
                    template=self.__template_service.normalize_template(sample_message),
                    count=count,
                    first_seen=first_seen,
                    last_seen=last_seen,
                    severity=severity,
                    release=release,
                    sample_message=sample_message,
                    sample_stacktrace=stacktrace,
                    sample_trace_id=trace_id,
                    evidence=EvidenceRef(
                        backend=self.__backend_name,
                        timestamp=last_seen,
                        evidence_id=short_id,
                        deep_link=permalink,
                        query_hint=search_query or None,
                    ),
                ),
            )

        groups.sort(key=lambda item: (-item.count, -item.last_seen.timestamp()))
        return groups[: query.limit]

    async def list_deployments(self, query: DeploymentQuery) -> list[DeploymentEvent]:
        opts = query.binding_options
        project = str(opts.get('project') or query.service_selector).strip()
        environment = query.environment or opts.get('environment') or self.__default_environment

        org = quote(self.__organization, safe='')
        proj = quote(project, safe='')
        response = await self.__http_client.get(
            f'{self.__base_url}/api/0/projects/{org}/{proj}/releases/',
            params={'per_page': min(max(query.limit * 2, 20), 100)},
            headers=self.__headers,
        )
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(self.__backend_name, f'Sentry releases query returned HTTP {response.status_code}.')
        if response.status_code >= 400:
            raise AdapterQueryError(
                self.__backend_name,
                f'Sentry releases query failed with HTTP {response.status_code}: {response.text[:200]}',
            )

        raw_releases = response.json()
        if not isinstance(raw_releases, list):
            return []

        events: list[DeploymentEvent] = []
        for item in raw_releases:
            if not isinstance(item, dict):
                continue
            version = str(item.get('version') or '').strip()
            if not version:
                continue
            raw_ts = item.get('dateReleased') or item.get('dateCreated')
            if not isinstance(raw_ts, str) or not raw_ts:
                continue
            deployed_at = parse_timestamp(raw_ts)
            if deployed_at < query.window.start or deployed_at > query.window.end:
                continue

            last_commit = item.get('lastCommit') if isinstance(item.get('lastCommit'), dict) else {}
            commit_id = str(last_commit.get('id') or '').strip()
            commit_sha = commit_id[:12] if commit_id else None
            commit_msg = str(last_commit.get('message') or '').strip()
            summary = commit_msg.splitlines()[0] if commit_msg else f'Sentry release {item.get("shortVersion") or version}'

            actor: str | None = None
            authors = item.get('authors')
            if isinstance(authors, list) and authors and isinstance(authors[0], dict):
                raw_actor = authors[0].get('name') or authors[0].get('email')
                if isinstance(raw_actor, str) and raw_actor.strip():
                    actor = raw_actor.strip()

            deep_link = f'{self.__base_url}/organizations/{org}/releases/{quote(version, safe="")}/'
            events.append(
                DeploymentEvent(
                    deployment_id=f'sentry-release:{version}',
                    service=query.service,
                    backend=self.__backend_name,
                    version=version,
                    deployed_at=deployed_at,
                    environment=str(environment) if environment else None,
                    actor=actor,
                    commit_sha=commit_sha,
                    summary=summary,
                    evidence=EvidenceRef(
                        backend=self.__backend_name,
                        timestamp=deployed_at,
                        evidence_id=version,
                        deep_link=deep_link,
                    ),
                ),
            )

        events.sort(key=lambda item: item.deployed_at, reverse=True)
        return events[: query.limit]
