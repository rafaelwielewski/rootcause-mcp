import re
from typing import Any
from urllib.parse import quote

import httpx

from rootcause_mcp.common.dates import parse_timestamp
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError, ConfigurationError
from rootcause_mcp.domain.contracts.telemetry_adapter import DeploymentQuery
from rootcause_mcp.domain.entities.deployment import DeploymentEvent
from rootcause_mcp.domain.entities.evidence import EvidenceRef

VALID_GITHUB_SOURCES = frozenset({'workflow_runs', 'releases', 'deployments'})
HEX_SHA_RE = re.compile(r'^[0-9a-f]{7,40}$', re.IGNORECASE)


def _summarize_release_body(name: str, body: str, max_chars: int = 280) -> str:
    cleaned_lines = [line.strip() for line in body.splitlines() if line.strip() and not line.strip().startswith('<!--')]
    if not cleaned_lines:
        return name
    joined = ' | '.join(cleaned_lines[:4])
    combined = f'{name} — {joined}' if name and not joined.startswith(name) else joined
    return combined[:max_chars]


class GitHubDeploymentsClient:
    def __init__(
        self,
        *,
        backend_name: str,
        base_url: str,
        http_client: httpx.AsyncClient,
        auth_token: str | None = None,
        default_owner: str | None = None,
        default_source: str = 'workflow_runs',
        default_workflow: str | None = None,
        default_branch: str | None = None,
    ) -> None:
        if default_source not in VALID_GITHUB_SOURCES:
            raise ConfigurationError(
                f"GitHub backend '{backend_name}' has invalid source '{default_source}'. "
                f'Expected one of: {", ".join(sorted(VALID_GITHUB_SOURCES))}.',
            )
        self.__backend_name = backend_name
        self.__base_url = base_url.rstrip('/')
        self.__http_client = http_client
        self.__has_token = bool(auth_token and auth_token.strip())
        self.__headers: dict[str, str] = {
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
        }
        if auth_token and auth_token.strip():
            self.__headers['Authorization'] = f'Bearer {auth_token.strip()}'
        self.__default_owner = default_owner.strip() if isinstance(default_owner, str) and default_owner.strip() else None
        self.__default_source = default_source
        self.__default_workflow = default_workflow
        self.__default_branch = default_branch

    def __resolve_owner_repo(self, query: DeploymentQuery) -> tuple[str, str]:
        raw = str(query.binding_options.get('repository') or query.service_selector).strip()
        raw = raw.removeprefix('https://github.com/').removeprefix('http://github.com/').removesuffix('.git').strip('/')
        if '/' in raw:
            owner, repo = raw.split('/', maxsplit=1)
            return owner.strip(), repo.strip()
        if self.__default_owner and raw:
            return self.__default_owner, raw
        raise ConfigurationError(
            f"GitHub backend '{self.__backend_name}' expects service_selector or binding 'repository' as 'owner/repo' "
            f"(got '{raw}') or backend 'default_owner' configured.",
        )

    async def __get_json(self, path: str, *, params: dict[str, str | int] | None = None) -> Any:
        response = await self.__http_client.get(
            f'{self.__base_url}{path}',
            params=params,
            headers=self.__headers,
        )
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(
                self.__backend_name,
                f'GitHub API returned HTTP {response.status_code} for {path}.',
            )
        if response.status_code >= 400:
            raise AdapterQueryError(
                self.__backend_name,
                f'GitHub API query failed with HTTP {response.status_code}: {response.text[:200]}',
            )
        return response.json()

    async def check_connectivity(self) -> bool:
        path = '/user' if self.__has_token else '/rate_limit'
        response = await self.__http_client.get(f'{self.__base_url}{path}', headers=self.__headers)
        if response.status_code in (401, 403):
            raise AdapterAuthenticationError(self.__backend_name, f'GitHub API returned HTTP {response.status_code}.')
        return response.status_code == 200

    async def list_deployments(self, query: DeploymentQuery) -> list[DeploymentEvent]:
        owner, repo = self.__resolve_owner_repo(query)
        opts = query.binding_options
        source = str(opts.get('source') or self.__default_source).strip()
        if source not in VALID_GITHUB_SOURCES:
            raise ConfigurationError(
                f"GitHub binding for '{query.service}' has invalid source '{source}'. "
                f'Expected one of: {", ".join(sorted(VALID_GITHUB_SOURCES))}.',
            )

        if source == 'releases':
            return await self.__list_from_releases(owner, repo, query)
        if source == 'deployments':
            return await self.__list_from_deployments_api(owner, repo, query)
        return await self.__list_from_workflow_runs(owner, repo, query)

    async def __list_from_workflow_runs(self, owner: str, repo: str, query: DeploymentQuery) -> list[DeploymentEvent]:
        opts = query.binding_options
        workflow = opts.get('workflow', self.__default_workflow)
        branch = opts.get('branch', self.__default_branch)

        owner_q = quote(owner, safe='')
        repo_q = quote(repo, safe='')
        if isinstance(workflow, str) and workflow.strip():
            wf_q = quote(workflow.strip(), safe='')
            path = f'/repos/{owner_q}/{repo_q}/actions/workflows/{wf_q}/runs'
        else:
            path = f'/repos/{owner_q}/{repo_q}/actions/runs'

        params: dict[str, str | int] = {
            'status': 'completed',
            'per_page': min(max(query.limit * 2, 20), 100),
        }
        if isinstance(branch, str) and branch.strip():
            params['branch'] = branch.strip()

        payload = await self.__get_json(path, params=params)
        runs = payload.get('workflow_runs') if isinstance(payload, dict) else []
        if not isinstance(runs, list):
            return []

        events: list[DeploymentEvent] = []
        for run in runs:
            if not isinstance(run, dict):
                continue
            if str(run.get('conclusion') or '').lower() != 'success':
                continue
            raw_ts = run.get('updated_at') or run.get('run_started_at') or run.get('created_at')
            if not isinstance(raw_ts, str) or not raw_ts:
                continue
            deployed_at = parse_timestamp(raw_ts)
            if deployed_at < query.window.start or deployed_at > query.window.end:
                continue

            head_sha_full = str(run.get('head_sha') or '').strip()
            commit_sha = head_sha_full[:12] if head_sha_full else None
            head_branch = str(run.get('head_branch') or '').strip()
            version = head_branch or (commit_sha or f'run-{run.get("run_number", run.get("id", "unknown"))}')

            actor_obj = run.get('triggering_actor') or run.get('actor') or {}
            actor = str(actor_obj.get('login')).strip() if isinstance(actor_obj, dict) and actor_obj.get('login') else None

            wf_name = str(run.get('name') or 'workflow').strip()
            display_title = str(run.get('display_title') or '').strip()
            summary = f'{wf_name}: {display_title}' if display_title else wf_name
            html_url = str(run['html_url']) if run.get('html_url') else None
            run_id = str(run.get('id') or version)

            events.append(
                DeploymentEvent(
                    deployment_id=f'gh-run:{run_id}',
                    service=query.service,
                    backend=self.__backend_name,
                    version=version,
                    deployed_at=deployed_at,
                    environment=query.environment or opts.get('environment'),
                    actor=actor,
                    commit_sha=commit_sha,
                    summary=summary[:280],
                    evidence=EvidenceRef(
                        backend=self.__backend_name,
                        timestamp=deployed_at,
                        evidence_id=run_id,
                        deep_link=html_url,
                        query_hint=f'{owner}/{repo}',
                    ),
                ),
            )

        events.sort(key=lambda item: item.deployed_at, reverse=True)
        return events[: query.limit]

    async def __list_from_releases(self, owner: str, repo: str, query: DeploymentQuery) -> list[DeploymentEvent]:
        owner_q = quote(owner, safe='')
        repo_q = quote(repo, safe='')
        raw_releases = await self.__get_json(
            f'/repos/{owner_q}/{repo_q}/releases',
            params={'per_page': min(max(query.limit * 2, 20), 100)},
        )
        if not isinstance(raw_releases, list):
            return []

        events: list[DeploymentEvent] = []
        for rel in raw_releases:
            if not isinstance(rel, dict) or rel.get('draft') is True:
                continue
            tag = str(rel.get('tag_name') or '').strip()
            if not tag:
                continue
            raw_ts = rel.get('published_at') or rel.get('created_at')
            if not isinstance(raw_ts, str) or not raw_ts:
                continue
            deployed_at = parse_timestamp(raw_ts)
            if deployed_at < query.window.start or deployed_at > query.window.end:
                continue

            target = str(rel.get('target_commitish') or '').strip()
            commit_sha = target[:12] if HEX_SHA_RE.match(target) else None
            author = rel.get('author') if isinstance(rel.get('author'), dict) else {}
            actor = str(author['login']).strip() if author.get('login') else None
            rel_name = str(rel.get('name') or tag).strip()
            rel_body = str(rel.get('body') or '')
            summary = _summarize_release_body(rel_name, rel_body)
            html_url = str(rel['html_url']) if rel.get('html_url') else None

            events.append(
                DeploymentEvent(
                    deployment_id=f'gh-release:{rel.get("id", tag)}',
                    service=query.service,
                    backend=self.__backend_name,
                    version=tag,
                    deployed_at=deployed_at,
                    environment=query.environment or query.binding_options.get('environment'),
                    actor=actor,
                    commit_sha=commit_sha,
                    summary=summary,
                    evidence=EvidenceRef(
                        backend=self.__backend_name,
                        timestamp=deployed_at,
                        evidence_id=tag,
                        deep_link=html_url,
                        query_hint=f'{owner}/{repo}',
                    ),
                ),
            )

        events.sort(key=lambda item: item.deployed_at, reverse=True)
        return events[: query.limit]

    async def __list_from_deployments_api(self, owner: str, repo: str, query: DeploymentQuery) -> list[DeploymentEvent]:
        owner_q = quote(owner, safe='')
        repo_q = quote(repo, safe='')
        env_filter = query.environment or query.binding_options.get('environment')
        params: dict[str, str | int] = {'per_page': min(max(query.limit * 2, 20), 100)}
        if isinstance(env_filter, str) and env_filter.strip():
            params['environment'] = env_filter.strip()

        raw_deploys = await self.__get_json(f'/repos/{owner_q}/{repo_q}/deployments', params=params)
        if not isinstance(raw_deploys, list):
            return []

        events: list[DeploymentEvent] = []
        for dep in raw_deploys:
            if not isinstance(dep, dict):
                continue
            raw_ts = dep.get('created_at') or dep.get('updated_at')
            if not isinstance(raw_ts, str) or not raw_ts:
                continue
            deployed_at = parse_timestamp(raw_ts)
            if deployed_at < query.window.start or deployed_at > query.window.end:
                continue

            sha_full = str(dep.get('sha') or '').strip()
            commit_sha = sha_full[:12] if sha_full else None
            ref = str(dep.get('ref') or commit_sha or 'unknown').strip()
            dep_env = str(dep.get('environment') or env_filter or '').strip() or None
            creator = dep.get('creator') if isinstance(dep.get('creator'), dict) else {}
            actor = str(creator['login']).strip() if creator.get('login') else None
            desc = str(dep.get('description') or '').strip()
            summary = desc or f'Deploy {ref} to {dep_env or "default"}'
            dep_id = str(dep.get('id') or ref)

            events.append(
                DeploymentEvent(
                    deployment_id=f'gh-deploy:{dep_id}',
                    service=query.service,
                    backend=self.__backend_name,
                    version=ref,
                    deployed_at=deployed_at,
                    environment=dep_env,
                    actor=actor,
                    commit_sha=commit_sha,
                    summary=summary[:280],
                    evidence=EvidenceRef(
                        backend=self.__backend_name,
                        timestamp=deployed_at,
                        evidence_id=dep_id,
                        deep_link=f'https://github.com/{owner}/{repo}/deployments',
                        query_hint=f'{owner}/{repo}',
                    ),
                ),
            )

        events.sort(key=lambda item: item.deployed_at, reverse=True)
        return events[: query.limit]
