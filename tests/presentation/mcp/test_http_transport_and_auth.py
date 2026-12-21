import json
import sys
import time
import types
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from rootcause_mcp.common.errors import ConfigurationError
from rootcause_mcp.common.settings import (
    AppConfig,
    BackendConfig,
    RemoteAuthConfig,
    ServiceBackendBindingConfig,
    ServiceConfig,
)
from rootcause_mcp.presentation.cli.main import app as cli_app
from rootcause_mcp.presentation.mcp.auth import (
    build_auth_components,
    build_transport_security,
    JwksJwtTokenVerifier,
    OAuthIntrospectionTokenVerifier,
    StaticBearerTokenVerifier,
)
from rootcause_mcp.presentation.mcp.http_app import create_streamable_http_app
from tests.adapters.test_registry_and_lgtm import _build_lgtm_mock_transport


async def test_should_verify_static_bearer_tokens_and_reject_invalid_or_empty_config() -> None:
    # Given
    verifier = StaticBearerTokenVerifier(
        tokens=['secret-token-a', 'secret-token-b'],
        scopes=['rootcause:read'],
        resource_server_url='https://mcp.example.com/mcp',
    )

    # When
    valid = await verifier.verify_token('secret-token-b')
    invalid = await verifier.verify_token('wrong-token')

    # Then
    assert valid is not None
    assert valid.client_id == 'static-bearer'
    assert valid.scopes == ['rootcause:read']
    assert valid.resource == 'https://mcp.example.com/mcp'
    assert invalid is None

    with pytest.raises(ConfigurationError, match='bearer_tokens'):
        StaticBearerTokenVerifier(tokens=['   '], scopes=['rootcause:read'])


async def test_should_verify_oauth_introspection_tokens_with_caching_and_expiry_checks() -> None:
    # Given
    call_count = 0
    future_exp = int(time.time()) + 300
    past_exp = int(time.time()) - 60

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        body = request.content.decode()
        if 'token=good-tok' in body:
            return httpx.Response(
                200,
                json={
                    'active': True,
                    'scope': 'rootcause:read profile',
                    'aud': ['https://other.example', 'https://mcp.example.com/mcp'],
                    'client_id': 'oncall-cli',
                    'sub': 'user-42',
                    'exp': future_exp,
                },
            )
        if 'token=expired-tok' in body:
            return httpx.Response(200, json={'active': True, 'exp': past_exp, 'scope': 'rootcause:read'})
        if 'token=inactive-tok' in body:
            return httpx.Response(200, json={'active': False})
        return httpx.Response(503, text='idp unavailable')

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as auth_http:
        verifier = OAuthIntrospectionTokenVerifier(
            introspection_url='https://idp.example.com/oauth2/introspect',
            http_client=auth_http,
            client_id='mcp-rs',
            client_secret='mcp-secret',
            resource_server_url='https://mcp.example.com/mcp',
            cache_ttl_seconds=60,
        )

        # When
        first = await verifier.verify_token('good-tok')
        second = await verifier.verify_token('good-tok')
        expired = await verifier.verify_token('expired-tok')
        inactive = await verifier.verify_token('inactive-tok')
        idp_down = await verifier.verify_token('boom-tok')

    # Then
    assert first is not None
    assert second is not None
    assert first.client_id == 'oncall-cli'
    assert first.subject == 'user-42'
    assert first.resource == 'https://mcp.example.com/mcp'
    assert 'rootcause:read' in first.scopes
    assert call_count == 4  # good-tok second call served from cache
    assert expired is None
    assert inactive is None
    assert idp_down is None


async def test_should_verify_jwks_jwt_tokens_via_optional_pyjwt_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given
    class FakeSigningKey:
        key = 'fake-public-key'

    class FakePyJWKClient:
        def __init__(self, url: str) -> None:
            self.url = url

        def get_signing_key_from_jwt(self, token: str) -> FakeSigningKey:
            if token == 'bad-jwt':
                raise ValueError('invalid header')
            return FakeSigningKey()

    fake_jwt = types.ModuleType('jwt')
    fake_jwt.PyJWKClient = FakePyJWKClient  # type: ignore[attr-defined]
    fake_jwt.decode = lambda token, **_kwargs: {  # type: ignore[attr-defined]
        'sub': 'sre-alice',
        'azp': 'mcp-client',
        'scp': ['rootcause:read'],
        'aud': 'https://mcp.example.com/mcp',
        'exp': int(time.time()) + 600,
    }
    monkeypatch.setitem(sys.modules, 'jwt', fake_jwt)

    verifier = JwksJwtTokenVerifier(
        jwks_url='https://idp.example.com/.well-known/jwks.json',
        issuer_url='https://idp.example.com',
        audience='https://mcp.example.com/mcp',
    )

    # When
    valid = await verifier.verify_token('valid-jwt')
    invalid = await verifier.verify_token('bad-jwt')

    # Then
    assert valid is not None
    assert valid.subject == 'sre-alice'
    assert valid.client_id == 'mcp-client'
    assert valid.scopes == ['rootcause:read']
    assert valid.resource == 'https://mcp.example.com/mcp'
    assert invalid is None


def test_should_build_auth_components_and_transport_security_policies() -> None:
    # Given / When / Then
    assert build_auth_components(RemoteAuthConfig(mode='none')) == (None, None)

    with pytest.raises(ConfigurationError, match='issuer_url'):
        build_auth_components(RemoteAuthConfig(mode='oauth_introspection', introspection_url='https://idp/introspect'))

    with pytest.raises(ConfigurationError, match='jwks_url'):
        build_auth_components(RemoteAuthConfig(mode='jwt_jwks', issuer_url='https://idp.example.com'))

    loopback_sec = build_transport_security(RemoteAuthConfig(), host='127.0.0.1')
    assert loopback_sec.enable_dns_rebinding_protection is True

    cloud_sec = build_transport_security(RemoteAuthConfig(), host='0.0.0.0')
    assert cloud_sec.enable_dns_rebinding_protection is False

    explicit_sec = build_transport_security(
        RemoteAuthConfig(allowed_hosts=['mcp.example.com'], allowed_origins=['https://app.example.com']),
        host='0.0.0.0',
    )
    assert explicit_sec.enable_dns_rebinding_protection is True
    assert explicit_sec.allowed_hosts == ['mcp.example.com']


def test_should_enforce_oauth_bearer_auth_and_serve_mcp_over_streamable_http() -> None:
    # Given: Streamable HTTP app protected by RFC 7662 OAuth introspection.
    future_exp = int(time.time()) + 300

    def idp_handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        if 'token=valid-read-token' in body:
            return httpx.Response(
                200,
                json={
                    'active': True,
                    'scope': 'rootcause:read',
                    'resource': 'https://mcp.example.com/mcp',
                    'client_id': 'claude-remote',
                    'exp': future_exp,
                },
            )
        if 'token=insufficient-scope-token' in body:
            return httpx.Response(
                200,
                json={
                    'active': True,
                    'scope': 'other:scope',
                    'resource': 'https://mcp.example.com/mcp',
                    'client_id': 'limited-client',
                    'exp': future_exp,
                },
            )
        return httpx.Response(200, json={'active': False})

    app_cfg = AppConfig(
        backends={
            'local_lgtm': BackendConfig(
                type='lgtm',
                options={
                    'grafana_url': 'http://grafana.test',
                    'loki_url': 'http://loki.test',
                    'tempo_url': 'http://tempo.test',
                    'prometheus_url': 'http://prom.test',
                },
            ),
        },
        services={
            'checkout-service': ServiceConfig(
                environment='production',
                backends=[ServiceBackendBindingConfig(backend='local_lgtm', service_selector='checkout-service')],
            ),
        },
        auth=RemoteAuthConfig(
            mode='oauth_introspection',
            issuer_url='https://idp.example.com',
            resource_server_url='https://mcp.example.com/mcp',
            introspection_url='https://idp.example.com/oauth2/introspect',
            required_scopes=['rootcause:read'],
            validate_token_resource=True,
        ),
    )

    lgtm_client = httpx.AsyncClient(transport=_build_lgtm_mock_transport())
    auth_client = httpx.AsyncClient(transport=httpx.MockTransport(idp_handler))
    asgi_app = create_streamable_http_app(
        config=app_cfg,
        host='0.0.0.0',
        path='/mcp',
        stateless=True,
        http_client=lgtm_client,
        auth_http_client=auth_client,
    )

    mcp_headers = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}
    list_services_rpc = {
        'jsonrpc': '2.0',
        'id': 1,
        'method': 'tools/call',
        'params': {'name': 'list_services', 'arguments': {}},
    }

    # When / Then
    with TestClient(asgi_app) as client:
        # 1. Public healthz probe works without auth
        health_resp = client.get('/healthz')
        assert health_resp.status_code == 200
        assert health_resp.json()['status'] == 'ok'

        # 2. RFC 9728 Protected Resource Metadata advertises issuer and required scopes
        meta_resp = client.get('/.well-known/oauth-protected-resource/mcp')
        assert meta_resp.status_code == 200
        meta = meta_resp.json()
        assert meta['resource'] == 'https://mcp.example.com/mcp'
        assert 'https://idp.example.com' in meta['authorization_servers']
        assert meta['scopes_supported'] == ['rootcause:read']

        # 3. Missing token -> 401 Unauthorized
        unauth_resp = client.post('/mcp', headers=mcp_headers, json=list_services_rpc)
        assert unauth_resp.status_code == 401

        # 4. Token lacking required scope -> 403 Forbidden
        forbidden_resp = client.post(
            '/mcp',
            headers={**mcp_headers, 'Authorization': 'Bearer insufficient-scope-token'},
            json=list_services_rpc,
        )
        assert forbidden_resp.status_code == 403

        # 5. Valid Bearer token executes read-only MCP tool over Streamable HTTP
        ok_resp = client.post(
            '/mcp',
            headers={**mcp_headers, 'Authorization': 'Bearer valid-read-token'},
            json=list_services_rpc,
        )
        assert ok_resp.status_code == 200
        raw_body = ok_resp.text
        # Streamable HTTP responds with SSE or JSON containing the structured tool result.
        if 'data:' in raw_body:
            data_lines = [line[5:].strip() for line in raw_body.splitlines() if line.startswith('data:')]
            rpc_payload = json.loads(data_lines[-1])
        else:
            rpc_payload = ok_resp.json()
        structured: dict[str, Any] = rpc_payload['result']['structuredContent']
        assert structured['total_services'] == 1
        assert structured['services'][0]['name'] == 'checkout-service'


def test_should_reject_unsupported_transport_in_cli_serve() -> None:
    # Given
    runner = CliRunner()

    # When
    result = runner.invoke(cli_app, ['serve', '--transport', 'invalid-transport'])

    # Then
    assert result.exit_code == 2
    assert 'Unsupported transport' in result.output
