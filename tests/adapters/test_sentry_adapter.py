from datetime import datetime, timedelta, UTC
from typing import Any

import httpx
import pytest
from mcp.client import Client

from rootcause_mcp.adapters.registry import build_configured_adapters
from rootcause_mcp.adapters.sentry.adapter import SentryAdapter
from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.enums import AdapterCapability, Severity
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError, ConfigurationError
from rootcause_mcp.common.settings import AppConfig, BackendConfig, ServiceBackendBindingConfig, ServiceConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import DeploymentQuery, ErrorGroupQuery
from rootcause_mcp.presentation.mcp.server import create_mcp_server


def _window() -> TimeWindow:
    end = datetime(2026, 6, 15, 14, 30, 0, tzinfo=UTC)
    return TimeWindow(start=end - timedelta(hours=2), end=end)


def _build_sentry_mock_transport(captured: list[dict[str, Any]] | None = None) -> httpx.MockTransport:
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
        if path == '/api/0/organizations/acme-org/':
            return httpx.Response(200, json={'slug': 'acme-org', 'name': 'Acme Corp'})

        if path == '/api/0/projects/acme-org/mobile-app/issues/':
            return httpx.Response(
                200,
                json=[
                    {
                        'id': '101',
                        'shortId': 'MOB-101',
                        'title': 'NullPointerException: Missing cart session token',
                        'culprit': 'lib/checkout/cart_controller.dart',
                        'count': '42',
                        'level': 'error',
                        'firstSeen': '2026-06-15T13:10:00Z',
                        'lastSeen': '2026-06-15T14:25:00Z',
                        'permalink': 'https://sentry.test/organizations/acme-org/issues/101/',
                        'metadata': {'type': 'NullPointerException', 'value': 'Missing cart session token'},
                        'lastRelease': {'version': 'mobile-app@2.3.1+44'},
                    },
                    {
                        'id': '102',
                        'shortId': 'MOB-102',
                        'title': 'SocketTimeoutException: upstream connect timed out',
                        'culprit': 'lib/network/api_client.dart',
                        'count': '7',
                        'level': 'fatal',
                        'firstSeen': '2026-06-15T14:00:00Z',
                        'lastSeen': '2026-06-15T14:20:00Z',
                        'permalink': 'https://sentry.test/organizations/acme-org/issues/102/',
                        'metadata': {'type': 'SocketTimeoutException', 'value': 'upstream connect timed out'},
                    },
                ],
            )

        if path == '/api/0/organizations/acme-org/issues/101/events/latest/':
            return httpx.Response(
                200,
                json={
                    'eventID': 'evt-101',
                    'release': {'version': 'mobile-app@2.3.1+44'},
                    'contexts': {'trace': {'trace_id': '1234567890abcdef1234567890abcdef'}},
                    'entries': [
                        {
                            'type': 'exception',
                            'data': {
                                'values': [
                                    {
                                        'type': 'NullPointerException',
                                        'value': 'Missing cart session token',
                                        'stacktrace': {
                                            'frames': [
                                                {
                                                    'filename': 'lib/checkout/cart_controller.dart',
                                                    'lineNo': 84,
                                                    'function': 'submitOrder',
                                                },
                                            ],
                                        },
                                    },
                                ],
                            },
                        },
                    ],
                },
            )

        if path == '/api/0/organizations/acme-org/issues/102/events/latest/':
            # Simulate partial failure enriching the second issue — must degrade gracefully.
            return httpx.Response(503, text='temporarily unavailable')

        if path == '/api/0/projects/acme-org/mobile-app/releases/':
            return httpx.Response(
                200,
                json=[
                    {
                        'version': 'mobile-app@2.3.1+44',
                        'shortVersion': '2.3.1+44',
                        'dateReleased': '2026-06-15T13:05:00Z',
                        'lastCommit': {
                            'id': '9f8e7d6c5b4a3210fedcba98',
                            'message': 'feat(checkout): switch to v2 cart token\n\nDetailed notes.',
                        },
                        'authors': [{'name': 'Release Bot', 'email': 'bot@acme.example'}],
                    },
                    {
                        'version': 'mobile-app@2.3.0+40',
                        'shortVersion': '2.3.0+40',
                        'dateReleased': '2026-06-14T10:00:00Z',  # Outside 2h window.
                    },
                ],
            )

        return httpx.Response(404, json={'detail': 'not found'})

    return httpx.MockTransport(handler)


async def test_should_query_sentry_issues_with_event_enrichment_and_releases() -> None:
    # Given
    captured: list[dict[str, Any]] = []
    backend_cfg = BackendConfig(
        type='sentry',
        options={
            'organization': 'acme-org',
            'auth_token': 'sntrys_read_only_token',
            'base_url': 'https://sentry.test',
            'environment': 'production',
        },
    )
    window = _window()

    async with httpx.AsyncClient(transport=_build_sentry_mock_transport(captured)) as http_client:
        adapter = SentryAdapter(name='sentry_prod', config=backend_cfg, http_client=http_client)

        # When
        healthy = await adapter.check_connectivity()
        groups = await adapter.query_error_groups(
            ErrorGroupQuery(
                service='mobile-app',
                service_selector='mobile-app',
                window=window,
                query_text='cart',
                limit=10,
            ),
        )
        deployments = await adapter.list_deployments(
            DeploymentQuery(service='mobile-app', service_selector='mobile-app', window=window, limit=10),
        )

    # Then
    assert adapter.backend_type == 'sentry'
    assert adapter.capabilities == frozenset({AdapterCapability.ERRORS, AdapterCapability.DEPLOYMENTS})
    assert healthy is True
    assert captured[0]['auth'] == 'Bearer sntrys_read_only_token'
    assert captured[1]['params']['environment'] == 'production'
    assert 'cart' in captured[1]['params']['query']

    assert len(groups) == 2
    assert groups[0].fingerprint == 'MOB-101'
    assert groups[0].count == 42
    assert groups[0].release == 'mobile-app@2.3.1+44'
    assert groups[0].sample_trace_id == '1234567890abcdef1234567890abcdef'
    assert groups[0].sample_stacktrace is not None
    assert 'submitOrder' in groups[0].sample_stacktrace
    assert groups[0].evidence is not None
    assert groups[0].evidence.deep_link == 'https://sentry.test/organizations/acme-org/issues/101/'

    assert groups[1].fingerprint == 'MOB-102'
    assert groups[1].severity == Severity.CRITICAL
    assert groups[1].sample_stacktrace is None

    assert len(deployments) == 1
    assert deployments[0].version == 'mobile-app@2.3.1+44'
    assert deployments[0].commit_sha == '9f8e7d6c5b4a'
    assert deployments[0].actor == 'Release Bot'
    assert deployments[0].summary == 'feat(checkout): switch to v2 cart token'


async def test_should_raise_typed_errors_on_sentry_config_auth_and_http_failures() -> None:
    # Given
    def _error_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith('/acme-org/'):
            return httpx.Response(401, json={'detail': 'Invalid token'})
        if request.url.path.endswith('/issues/'):
            return httpx.Response(403, json={'detail': 'Forbidden'})
        return httpx.Response(500, text='Sentry upstream error')

    # When / Then
    with pytest.raises(ConfigurationError, match='organization'):
        SentryAdapter(name='s', config=BackendConfig(type='sentry', options={'auth_token': 'tok'}), http_client=httpx.AsyncClient())
    with pytest.raises(ConfigurationError, match='auth_token'):
        SentryAdapter(name='s', config=BackendConfig(type='sentry', options={'organization': 'org'}), http_client=httpx.AsyncClient())

    async with httpx.AsyncClient(transport=httpx.MockTransport(_error_handler)) as http_client:
        adapter = SentryAdapter(
            name='sentry_prod',
            config=BackendConfig(
                type='sentry',
                options={'organization': 'acme-org', 'auth_token': 'tok', 'base_url': 'https://sentry.test'},
            ),
            http_client=http_client,
        )
        with pytest.raises(AdapterAuthenticationError):
            await adapter.check_connectivity()
        with pytest.raises(AdapterAuthenticationError):
            await adapter.query_error_groups(ErrorGroupQuery(service='app', service_selector='app', window=_window()))
        with pytest.raises(AdapterQueryError):
            await adapter.list_deployments(DeploymentQuery(service='app', service_selector='app', window=_window()))


async def test_should_fan_out_across_gcp_logging_and_sentry_together_with_partial_failure_resilience() -> None:
    # Given: a single service bound to both GCP Cloud Logging (logs+errors) and Sentry (errors+deployments).
    now_iso = datetime.now(UTC).isoformat().replace('+00:00', 'Z')

    def _combined_handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == 'logging.test' and request.url.path == '/v2/entries:list':
            return httpx.Response(
                200,
                json={
                    'entries': [
                        {
                            'timestamp': now_iso,
                            'severity': 'ERROR',
                            'textPayload': (
                                '[ERROR] CheckoutTimeoutError: payment provider timeout [trace_id=1234567890abcdef1234567890abcdef]'
                            ),
                            'resource': {'type': 'gae_app', 'labels': {'module_id': 'orders-api', 'version_id': 'v3.2.0'}},
                        },
                    ],
                },
            )
        if host == 'sentry.test' and request.url.path == '/api/0/projects/acme-org/orders-api/issues/':
            return httpx.Response(
                200,
                json=[
                    {
                        'id': '201',
                        'shortId': 'ORD-201',
                        'title': 'CheckoutTimeoutError: payment provider timeout',
                        'count': '15',
                        'level': 'error',
                        'firstSeen': now_iso,
                        'lastSeen': now_iso,
                        'metadata': {'type': 'CheckoutTimeoutError', 'value': 'payment provider timeout'},
                        'lastRelease': {'version': 'v3.2.0'},
                    },
                ],
            )
        if host == 'sentry.test' and request.url.path == '/api/0/organizations/acme-org/issues/201/events/latest/':
            return httpx.Response(
                200,
                json={'contexts': {'trace': {'trace_id': '1234567890abcdef1234567890abcdef'}}},
            )
        if host == 'sentry.test' and request.url.path == '/api/0/projects/acme-org/orders-api/releases/':
            # Simulate Sentry releases endpoint failing while issues and GCP logs still succeed.
            return httpx.Response(503, text='releases temporarily degraded')
        return httpx.Response(404)

    app_cfg = AppConfig(
        backends={
            'gcp_prod': BackendConfig(
                type='gcp_logging',
                options={
                    'project_id': 'acme-prod',
                    'base_url': 'https://logging.test',
                    'resource_type': 'gae_app',
                    'auth_token': 'gcp-tok',
                },
            ),
            'sentry_prod': BackendConfig(
                type='sentry',
                options={
                    'organization': 'acme-org',
                    'auth_token': 'sentry-tok',
                    'base_url': 'https://sentry.test',
                },
            ),
        },
        services={
            'orders-api': ServiceConfig(
                environment='production',
                backends=[
                    ServiceBackendBindingConfig(backend='gcp_prod', service_selector='orders-api'),
                    ServiceBackendBindingConfig(backend='sentry_prod', service_selector='orders-api'),
                ],
            ),
        },
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_combined_handler)) as http_client:
        adapters = build_configured_adapters(app_cfg, http_client)
        assert isinstance(adapters['sentry_prod'], SentryAdapter)

        server = create_mcp_server(config=app_cfg, http_client=http_client)

        # When
        async with Client(server) as client:
            overview = await client.call_tool('investigate_window', {'service': 'orders-api', 'window': '1h'})
            logs_res = await client.call_tool(
                'search_logs',
                {'service': 'orders-api', 'window': '1h', 'trace_id': '1234567890abcdef1234567890abcdef'},
            )

    # Then
    assert overview.is_error is not True
    data = overview.structured_content
    assert data is not None
    assert data['error_count'] == 16  # 15 from Sentry + 1 from GCP Cloud Logging
    assert '1234567890abcdef1234567890abcdef' in data['sample_trace_ids']
    # Releases 503 surfaces cleanly as a partial warning without aborting the investigation.
    assert any(w['backend'] == 'sentry_prod' and w['capability'] == 'deployments' for w in data['warnings'])

    assert logs_res.is_error is not True
    assert logs_res.structured_content is not None
    assert logs_res.structured_content['total_matched'] == 1
