import json
import sys
import types
from datetime import datetime, timedelta, UTC
from typing import Any

import httpx
import pytest
from mcp.client import Client

from rootcause_mcp.adapters.gcp_logging.adapter import GcpLoggingAdapter
from rootcause_mcp.adapters.gcp_logging.auth import GoogleAuthTokenProvider, StaticTokenProvider
from rootcause_mcp.adapters.gcp_logging.client import GcpLoggingClient
from rootcause_mcp.adapters.registry import build_configured_adapters
from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.enums import AdapterCapability, Severity
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError, ConfigurationError
from rootcause_mcp.common.settings import AppConfig, BackendConfig, ServiceBackendBindingConfig, ServiceConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import ErrorGroupQuery, LogQuery
from rootcause_mcp.domain.services.log_template_service import LogTemplateService
from rootcause_mcp.presentation.mcp.server import create_mcp_server


def _window() -> TimeWindow:
    end = datetime(2026, 6, 15, 14, 30, 0, tzinfo=UTC)
    return TimeWindow(start=end - timedelta(minutes=30), end=end)


def _build_gcp_mock_transport(captured_requests: list[dict[str, Any]] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured_requests is not None:
            body = json.loads(request.content.decode()) if request.content else None
            captured_requests.append(
                {
                    'method': request.method,
                    'path': request.url.path,
                    'headers': dict(request.headers),
                    'body': body,
                },
            )

        if request.url.path == '/v2/projects/demo-gcp-proj/logs':
            return httpx.Response(200, json={'logNames': ['projects/demo-gcp-proj/logs/stdout']})

        if request.url.path == '/v2/entries:list':
            body = json.loads(request.content.decode())
            if body.get('pageToken') == 'page-2':
                return httpx.Response(
                    200,
                    json={
                        'entries': [
                            {
                                'timestamp': '2026-06-15T14:22:00Z',
                                'severity': 'WARNING',
                                'protoPayload': {
                                    'method': 'POST',
                                    'resource': '/api/orders',
                                    'status': 502,
                                    'latency': '2.104s',
                                    'line': [{'severity': 'ERROR', 'logMessage': 'Upstream gateway 502 for order=991'}],
                                },
                                'resource': {'type': 'gae_app', 'labels': {'module_id': 'billing-api', 'version_id': '20260615t1400'}},
                            },
                            {
                                'timestamp': '2026-06-15T14:21:00Z',
                                'severity': 'INFO',
                                'protoPayload': {'method': 'GET', 'resource': '/api/items', 'status': 200, 'latency': '0.042s'},
                            },
                            {
                                'timestamp': '2026-06-15T14:20:30Z',
                                'severity': 'INFO',
                                'httpRequest': {'requestMethod': 'GET', 'requestUrl': '/ping', 'status': 200},
                            },
                            {
                                'timestamp': '2026-06-15T14:20:00Z',
                                'severity': 'INFO',
                            },
                        ],
                    },
                )

            return httpx.Response(
                200,
                json={
                    'entries': [
                        {
                            'timestamp': '2026-06-15T14:25:00Z',
                            'severity': 'DEFAULT',
                            'insertId': 'ins-1',
                            'textPayload': (
                                '[ERROR] DatabasePoolExhausted: timeout acquiring connection for tenant=4812 '
                                '[trace_id=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa]'
                            ),
                            'resource': {'type': 'gae_app', 'labels': {'module_id': 'billing-api', 'version_id': '20260615t1400'}},
                            'labels': {'env': 'production'},
                        },
                        {
                            'timestamp': '2026-06-15T14:24:30Z',
                            'severity': 'ERROR',
                            'insertId': 'ins-2',
                            'textPayload': (
                                '[ERROR] DatabasePoolExhausted: timeout acquiring connection for tenant=7730 '
                                '[trace_id=cccccccccccccccccccccccccccccccc]'
                            ),
                            'resource': {'type': 'gae_app', 'labels': {'module_id': 'billing-api', 'version_id': '20260615t1400'}},
                        },
                        {
                            'timestamp': '2026-06-15T14:24:00Z',
                            'severity': 'ERROR',
                            'insertId': 'ins-3',
                            'jsonPayload': {
                                'message': 'PaymentWebhookSignatureError: invalid HMAC header',
                                'pool_size': 20,
                            },
                            'trace': 'projects/demo-gcp-proj/traces/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
                            'spanId': '00f067aa0ba902b7',
                            'resource': {'type': 'gae_app', 'labels': {'module_id': 'billing-api', 'version_id': '20260615t1400'}},
                        },
                    ],
                    'nextPageToken': 'page-2',
                },
            )

        return httpx.Response(404, json={'error': 'not found'})

    return httpx.MockTransport(handler)


def test_should_build_cloud_logging_filters_for_gae_cloud_run_traces_and_extra_filters() -> None:
    # Given
    async def _tok() -> str:
        return 'tok'

    client = GcpLoggingClient(
        backend_name='gcp_prod',
        project_id='demo-gcp-proj',
        base_url='https://logging.googleapis.com',
        http_client=httpx.AsyncClient(),
        token_provider=_tok,
        template_service=LogTemplateService(),
        resource_type='gae_app',
        extra_filter='NOT textPayload:"healthcheck"',
    )
    window = _window()

    # When
    gae_filter = client.build_filter(
        LogQuery(
            service='billing-api',
            service_selector='billing-api',
            window=window,
            min_severity=Severity.ERROR,
            trace_id='aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
            query_text='DatabasePool',
            binding_options={'log_name': 'stdout', 'extra_filter': 'labels.tier="api"'},
        ),
    )
    cloud_run_filter = client.build_filter(
        LogQuery(
            service='worker',
            service_selector='worker-svc',
            window=window,
            binding_options={'resource_type': 'cloud_run_revision'},
        ),
    )
    custom_label_filter = client.build_filter(
        LogQuery(
            service='custom',
            service_selector='my-svc',
            window=window,
            binding_options={'resource_type': '', 'service_label_key': 'labels.app'},
        ),
    )

    # Then
    assert 'resource.type="gae_app"' in gae_filter
    assert 'resource.labels.module_id="billing-api"' in gae_filter
    assert 'logName="projects/demo-gcp-proj/logs/stdout"' in gae_filter
    assert 'severity>=ERROR' in gae_filter
    assert '(trace="projects/demo-gcp-proj/traces/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" OR "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")' in gae_filter
    assert '"DatabasePool"' in gae_filter
    assert '(NOT textPayload:"healthcheck")' in gae_filter
    assert '(labels.tier="api")' in gae_filter

    assert 'resource.type="cloud_run_revision"' in cloud_run_filter
    assert 'resource.labels.service_name="worker-svc"' in cloud_run_filter
    assert 'labels.app="my-svc"' in custom_label_filter


async def test_should_query_paginated_logs_and_group_errors_from_gcp_cloud_logging() -> None:
    # Given
    captured: list[dict[str, Any]] = []
    backend_cfg = BackendConfig(
        type='gcp_logging',
        options={
            'project_id': 'demo-gcp-proj',
            'base_url': 'https://logging.test',
            'resource_type': 'gae_app',
            'auth_token': 'secret-read-token',
            'quota_project_id': 'quota-proj',
        },
    )
    window = _window()

    async with httpx.AsyncClient(transport=_build_gcp_mock_transport(captured)) as http_client:
        adapter = GcpLoggingAdapter(name='gcp_prod', config=backend_cfg, http_client=http_client)

        # When
        healthy = await adapter.check_connectivity()
        logs = await adapter.query_logs(LogQuery(service='billing-api', service_selector='billing-api', window=window, limit=10))
        groups = await adapter.query_error_groups(
            ErrorGroupQuery(service='billing-api', service_selector='billing-api', window=window, limit=10),
        )

    # Then
    assert adapter.backend_type == 'gcp_logging'
    assert adapter.capabilities == frozenset({AdapterCapability.LOGS, AdapterCapability.ERRORS})
    assert healthy is True
    assert captured[0]['headers']['authorization'] == 'Bearer secret-read-token'
    assert captured[0]['headers']['x-goog-user-project'] == 'quota-proj'

    assert len(logs) == 7
    assert logs[0].severity == Severity.ERROR
    assert logs[0].trace_id == 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
    assert logs[0].evidence is not None
    assert logs[0].evidence.evidence_id == 'ins-1'
    assert logs[2].trace_id == 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
    assert logs[2].span_id == '00f067aa0ba902b7'
    assert logs[2].attributes['pool_size'] == 20
    assert logs[2].attributes['version'] == '20260615t1400'
    assert 'Upstream gateway 502' in logs[3].message
    assert 'GET /api/items -> HTTP 200' in logs[4].message
    assert 'GET /ping -> HTTP 200' in logs[5].message
    assert logs[6].message == '(empty log entry)'

    assert len(groups) == 2
    assert groups[0].count == 2
    assert groups[0].release == '20260615t1400'
    assert groups[0].sample_trace_id in ('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'cccccccccccccccccccccccccccccccc')
    assert groups[1].count == 1
    assert groups[1].sample_trace_id == 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'


async def test_should_raise_typed_errors_on_gcp_auth_config_and_http_failures() -> None:
    # Given
    def _error_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith('/logs'):
            return httpx.Response(403, json={'error': {'message': 'permission denied'}})
        return httpx.Response(500, text='internal backend error')

    # When / Then
    with pytest.raises(ConfigurationError, match='project_id'):
        GcpLoggingAdapter(name='bad_gcp', config=BackendConfig(type='gcp_logging', options={}), http_client=httpx.AsyncClient())

    with pytest.raises(ConfigurationError, match='cannot be empty'):
        StaticTokenProvider('   ')

    async with httpx.AsyncClient(transport=httpx.MockTransport(_error_handler)) as http_client:
        adapter = GcpLoggingAdapter(
            name='gcp_prod',
            config=BackendConfig(
                type='gcp_logging',
                options={'project_id': 'demo-gcp-proj', 'base_url': 'https://logging.test', 'auth_token': 'tok'},
            ),
            http_client=http_client,
        )
        with pytest.raises(AdapterAuthenticationError):
            await adapter.check_connectivity()
        with pytest.raises(AdapterQueryError):
            await adapter.query_logs(LogQuery(service='api', service_selector='api', window=_window()))


async def test_should_acquire_read_only_token_via_google_auth_adc_and_impersonation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    captured_scopes: list[list[str]] = []
    captured_impersonation: dict[str, Any] = {}

    class FakeCreds:
        def __init__(self) -> None:
            self.valid = False
            self.token: str | None = None

        def refresh(self, _request: Any) -> None:
            self.valid = True
            self.token = 'adc-read-only-token'

    class FakeImpersonatedCreds(FakeCreds):
        def __init__(self, *, source_credentials: Any, target_principal: str, target_scopes: list[str]) -> None:
            super().__init__()
            captured_impersonation['source'] = source_credentials
            captured_impersonation['target_principal'] = target_principal
            captured_impersonation['target_scopes'] = target_scopes

    fake_google = types.ModuleType('google')
    fake_auth = types.ModuleType('google.auth')
    fake_imp = types.ModuleType('google.auth.impersonated_credentials')
    fake_transport = types.ModuleType('google.auth.transport')
    fake_requests = types.ModuleType('google.auth.transport.requests')

    def _fake_default(*, scopes: list[str]) -> tuple[FakeCreds, str]:
        captured_scopes.append(scopes)
        return FakeCreds(), 'demo-gcp-proj'

    fake_auth.default = _fake_default  # type: ignore[attr-defined]
    fake_imp.Credentials = FakeImpersonatedCreds  # type: ignore[attr-defined]
    fake_requests.Request = object  # type: ignore[attr-defined]
    fake_auth.impersonated_credentials = fake_imp  # type: ignore[attr-defined]
    fake_google.auth = fake_auth  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, 'google', fake_google)
    monkeypatch.setitem(sys.modules, 'google.auth', fake_auth)
    monkeypatch.setitem(sys.modules, 'google.auth.impersonated_credentials', fake_imp)
    monkeypatch.setitem(sys.modules, 'google.auth.transport', fake_transport)
    monkeypatch.setitem(sys.modules, 'google.auth.transport.requests', fake_requests)

    provider = GoogleAuthTokenProvider(
        backend_name='gcp_prod',
        impersonate_service_account='readonly-sa@demo-gcp-proj.iam.gserviceaccount.com',
    )

    # When
    token_1 = await provider()
    token_2 = await provider()

    # Then
    assert token_1 == 'adc-read-only-token'
    assert token_2 == 'adc-read-only-token'
    assert captured_scopes == [['https://www.googleapis.com/auth/logging.read']]
    assert captured_impersonation['target_principal'] == 'readonly-sa@demo-gcp-proj.iam.gserviceaccount.com'
    assert captured_impersonation['target_scopes'] == ['https://www.googleapis.com/auth/logging.read']


async def test_should_investigate_gcp_logging_service_end_to_end_via_mcp_server() -> None:
    # Given
    app_cfg = AppConfig(
        backends={
            'gcp_prod': BackendConfig(
                type='gcp_logging',
                options={
                    'project_id': 'demo-gcp-proj',
                    'base_url': 'https://logging.test',
                    'resource_type': 'gae_app',
                    'auth_token': 'secret-read-token',
                },
            ),
        },
        services={
            'billing-api': ServiceConfig(
                environment='production',
                backends=[ServiceBackendBindingConfig(backend='gcp_prod', service_selector='billing-api')],
            ),
        },
    )

    async with httpx.AsyncClient(transport=_build_gcp_mock_transport()) as http_client:
        adapters = build_configured_adapters(app_cfg, http_client)
        assert isinstance(adapters['gcp_prod'], GcpLoggingAdapter)

        server = create_mcp_server(config=app_cfg, http_client=http_client)

        # When
        async with Client(server) as client:
            overview = await client.call_tool('investigate_window', {'service': 'billing-api', 'window': '30m'})
            errors = await client.call_tool('list_error_groups', {'service': 'billing-api', 'window': '30m'})

    # Then
    assert overview.is_error is not True
    assert overview.structured_content is not None
    assert overview.structured_content['error_count'] == 3
    assert len(overview.structured_content['top_errors']) == 2

    assert errors.is_error is not True
    assert errors.structured_content is not None
    assert errors.structured_content['total_groups'] == 2


async def test_should_acquire_and_cache_token_via_gcloud_cli_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given
    from rootcause_mcp.adapters.gcp_logging import auth as gcp_auth

    calls: list[list[str]] = []

    class FakeProc:
        def __init__(self, returncode: int, stdout: str = '', stderr: str = '') -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def _fake_run(cmd: list[str], **_kwargs: Any) -> FakeProc:
        calls.append(cmd)
        if '--account=broken@proj.iam.gserviceaccount.com' in cmd:
            return FakeProc(1, stderr='not authenticated')
        return FakeProc(0, stdout='ya29.cached-token\n')

    monkeypatch.setattr(gcp_auth.subprocess, 'run', _fake_run)
    provider = gcp_auth.GcloudCliTokenProvider(
        backend_name='gcp_prod',
        account='readonly@proj.iam.gserviceaccount.com',
        cache_ttl_seconds=3000,
    )
    failing_provider = gcp_auth.GcloudCliTokenProvider(
        backend_name='gcp_prod',
        account='broken@proj.iam.gserviceaccount.com',
    )

    # When
    first = await provider()
    second = await provider()

    # Then
    assert first == 'ya29.cached-token'
    assert second == 'ya29.cached-token'
    assert len(calls) == 1
    assert calls[0] == ['gcloud', 'auth', 'print-access-token', '--account=readonly@proj.iam.gserviceaccount.com']

    with pytest.raises(AdapterAuthenticationError, match='not authenticated'):
        await failing_provider()

    with pytest.raises(ConfigurationError, match='gcloud_account'):
        gcp_auth.GcloudCliTokenProvider(backend_name='gcp_prod', account='  ')
