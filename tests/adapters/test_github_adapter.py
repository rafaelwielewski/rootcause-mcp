import json
from datetime import datetime, timedelta, UTC
from typing import Any

import httpx
import pytest
from mcp.client import Client
from mcp.types import TextResourceContents

from rootcause_mcp.adapters.github.adapter import GitHubAdapter
from rootcause_mcp.adapters.registry import build_configured_adapters
from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.enums import AdapterCapability
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError, ConfigurationError
from rootcause_mcp.common.settings import AppConfig, BackendConfig, ServiceBackendBindingConfig, ServiceConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import DeploymentQuery
from rootcause_mcp.presentation.mcp.server import create_mcp_server


def _window() -> TimeWindow:
    end = datetime(2026, 6, 15, 14, 30, 0, tzinfo=UTC)
    return TimeWindow(start=end - timedelta(hours=3), end=end)


def _build_github_mock_transport(captured: list[dict[str, Any]] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(
                {
                    'path': request.url.path,
                    'params': dict(request.url.params),
                    'auth': request.headers.get('authorization'),
                },
            )

        path = request.url.path
        if path in ('/user', '/rate_limit'):
            return httpx.Response(200, json={'login': 'readonly-bot'})

        if path == '/repos/acme-org/orders-api/actions/workflows/deploy-prod.yml/runs':
            return httpx.Response(
                200,
                json={
                    'workflow_runs': [
                        {
                            'id': 9001,
                            'name': 'Deploy Production',
                            'display_title': 'Release v2.4.0 (#418)',
                            'head_branch': 'v2.4.0',
                            'head_sha': 'abc123def4567890fedcba9876543210',
                            'conclusion': 'success',
                            'updated_at': '2026-06-15T13:50:00Z',
                            'html_url': 'https://github.com/acme-org/orders-api/actions/runs/9001',
                            'triggering_actor': {'login': 'release-manager'},
                        },
                        {
                            'id': 9000,
                            'name': 'Deploy Production',
                            'display_title': 'Failed attempt',
                            'head_branch': 'v2.4.0-rc1',
                            'head_sha': '0000000000000000',
                            'conclusion': 'failure',
                            'updated_at': '2026-06-15T13:40:00Z',
                        },
                        {
                            'id': 8999,
                            'name': 'Deploy Production',
                            'display_title': 'Old deploy',
                            'head_branch': 'v2.3.9',
                            'head_sha': '1111111111111111',
                            'conclusion': 'success',
                            'updated_at': '2026-06-14T10:00:00Z',
                        },
                    ],
                },
            )

        if path == '/repos/acme-org/orders-api/releases':
            return httpx.Response(
                200,
                json=[
                    {
                        'id': 501,
                        'tag_name': 'v2.4.0',
                        'name': 'v2.4.0',
                        'draft': False,
                        'published_at': '2026-06-15T13:45:00Z',
                        'target_commitish': 'abc123def4567890',
                        'body': "## What's Changed\n* Fix payment timeout retry by @alice in #418\n* Optimize ledger query in #419",
                        'author': {'login': 'alice'},
                        'html_url': 'https://github.com/acme-org/orders-api/releases/tag/v2.4.0',
                    },
                    {
                        'id': 502,
                        'tag_name': 'v2.4.1-draft',
                        'draft': True,
                        'published_at': '2026-06-15T14:00:00Z',
                    },
                ],
            )

        if path == '/repos/acme-org/orders-api/deployments':
            return httpx.Response(
                200,
                json=[
                    {
                        'id': 701,
                        'ref': 'v2.4.0',
                        'sha': 'abc123def4567890',
                        'environment': 'production',
                        'description': 'Production rollout of v2.4.0',
                        'created_at': '2026-06-15T13:48:00Z',
                        'creator': {'login': 'github-actions[bot]'},
                    },
                ],
            )

        return httpx.Response(404, json={'message': 'Not Found'})

    return httpx.MockTransport(handler)


async def test_should_list_deployments_from_github_workflow_runs_releases_and_deployments_api() -> None:
    # Given
    captured: list[dict[str, Any]] = []
    backend_cfg = BackendConfig(
        type='github',
        options={
            'base_url': 'https://api.github.test',
            'auth_token': 'ghp_readonly_test',
            'default_owner': 'acme-org',
            'source': 'workflow_runs',
            'workflow': 'deploy-prod.yml',
        },
    )
    window = _window()

    async with httpx.AsyncClient(transport=_build_github_mock_transport(captured)) as http_client:
        adapter = GitHubAdapter(name='github_prod', config=backend_cfg, http_client=http_client)

        # When
        healthy = await adapter.check_connectivity()
        wf_events = await adapter.list_deployments(
            DeploymentQuery(service='orders-api', service_selector='orders-api', window=window, environment='production'),
        )
        rel_events = await adapter.list_deployments(
            DeploymentQuery(
                service='orders-api',
                service_selector='https://github.com/acme-org/orders-api.git',
                window=window,
                binding_options={'source': 'releases'},
            ),
        )
        dep_events = await adapter.list_deployments(
            DeploymentQuery(
                service='orders-api',
                service_selector='acme-org/orders-api',
                window=window,
                environment='production',
                binding_options={'source': 'deployments'},
            ),
        )

    # Then
    assert adapter.backend_type == 'github'
    assert adapter.capabilities == frozenset({AdapterCapability.DEPLOYMENTS})
    assert healthy is True
    assert captured[0]['auth'] == 'Bearer ghp_readonly_test'

    assert len(wf_events) == 1
    assert wf_events[0].version == 'v2.4.0'
    assert wf_events[0].commit_sha == 'abc123def456'
    assert wf_events[0].actor == 'release-manager'
    assert '#418' in (wf_events[0].summary or '')

    assert len(rel_events) == 1
    assert rel_events[0].version == 'v2.4.0'
    assert rel_events[0].commit_sha == 'abc123def456'
    assert '#418' in (rel_events[0].summary or '')
    assert '#419' in (rel_events[0].summary or '')

    assert len(dep_events) == 1
    assert dep_events[0].version == 'v2.4.0'
    assert dep_events[0].environment == 'production'
    assert dep_events[0].actor == 'github-actions[bot]'


async def test_should_raise_typed_errors_on_github_config_auth_and_http_failures() -> None:
    # Given
    def _err_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/user':
            return httpx.Response(401, json={'message': 'Bad credentials'})
        return httpx.Response(500, text='github error')

    # When / Then
    with pytest.raises(ConfigurationError, match='invalid source'):
        GitHubAdapter(name='gh', config=BackendConfig(type='github', options={'source': 'invalid'}), http_client=httpx.AsyncClient())

    async with httpx.AsyncClient(transport=httpx.MockTransport(_err_handler)) as http_client:
        adapter = GitHubAdapter(
            name='gh',
            config=BackendConfig(type='github', options={'base_url': 'https://api.github.test', 'auth_token': 'bad'}),
            http_client=http_client,
        )
        with pytest.raises(AdapterAuthenticationError):
            await adapter.check_connectivity()
        with pytest.raises(ConfigurationError, match='owner/repo'):
            await adapter.list_deployments(DeploymentQuery(service='api', service_selector='missing-owner', window=_window()))
        with pytest.raises(AdapterQueryError):
            await adapter.list_deployments(DeploymentQuery(service='api', service_selector='org/repo', window=_window()))


async def test_should_expose_service_repository_metadata_and_github_deployments_over_mcp() -> None:
    # Given
    now_iso = datetime.now(UTC).isoformat().replace('+00:00', 'Z')

    def _live_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/repos/acme-org/orders-api/releases':
            return httpx.Response(
                200,
                json=[
                    {
                        'id': 999,
                        'tag_name': 'v2.5.0',
                        'name': 'v2.5.0',
                        'draft': False,
                        'published_at': now_iso,
                        'body': '* Add caching in #430',
                        'author': {'login': 'bob'},
                        'html_url': 'https://github.com/acme-org/orders-api/releases/tag/v2.5.0',
                    },
                ],
            )
        return httpx.Response(404)

    app_cfg = AppConfig(
        backends={
            'github_prod': BackendConfig(
                type='github',
                options={'base_url': 'https://api.github.test', 'source': 'releases'},
            ),
        },
        services={
            'orders-api': ServiceConfig(
                environment='production',
                repository='https://github.com/acme-org/orders-api',
                backends=[ServiceBackendBindingConfig(backend='github_prod', service_selector='acme-org/orders-api')],
            ),
        },
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_live_handler)) as http_client:
        adapters = build_configured_adapters(app_cfg, http_client)
        assert isinstance(adapters['github_prod'], GitHubAdapter)

        server = create_mcp_server(config=app_cfg, http_client=http_client)

        # When
        async with Client(server) as client:
            services_res = await client.call_tool('list_services', {})
            topo_res = await client.read_resource('service://orders-api/topology')
            deploys_res = await client.call_tool('list_deployments', {'service': 'orders-api', 'window': '1h'})

    # Then
    assert services_res.structured_content is not None
    assert services_res.structured_content['services'][0]['repository'] == 'https://github.com/acme-org/orders-api'

    topo_content = topo_res.contents[0]
    assert isinstance(topo_content, TextResourceContents)
    topo_data = json.loads(topo_content.text)
    assert topo_data['repository'] == 'https://github.com/acme-org/orders-api'

    assert deploys_res.structured_content is not None
    assert deploys_res.structured_content['total_found'] == 1
    assert deploys_res.structured_content['deployments'][0]['version'] == 'v2.5.0'
