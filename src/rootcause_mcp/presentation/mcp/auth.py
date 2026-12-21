import asyncio
import hmac
import time
from typing import Any

import httpx
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings

from rootcause_mcp.common.errors import ConfigurationError
from rootcause_mcp.common.settings import RemoteAuthConfig


def _parse_scopes(raw_scopes: Any) -> list[str]:
    if isinstance(raw_scopes, str):
        return [item for item in raw_scopes.split() if item]
    if isinstance(raw_scopes, list):
        return [str(item).strip() for item in raw_scopes if str(item).strip()]
    return []


def _extract_matching_resource(aud_claim: Any, expected_resource: str | None) -> str | None:
    if isinstance(aud_claim, str) and aud_claim.strip():
        return aud_claim.strip()
    if isinstance(aud_claim, list):
        candidates = [str(item).strip() for item in aud_claim if str(item).strip()]
        if expected_resource and expected_resource in candidates:
            return expected_resource
        return candidates[0] if candidates else None
    return None


class StaticBearerTokenVerifier(TokenVerifier):
    def __init__(
        self,
        *,
        tokens: list[str],
        scopes: list[str],
        resource_server_url: str | None = None,
    ) -> None:
        cleaned = [tok.strip() for tok in tokens if tok.strip()]
        if not cleaned:
            raise ConfigurationError("auth.mode='static_bearer' requires at least one non-empty token in auth.bearer_tokens.")
        self.__tokens = cleaned
        self.__scopes = list(scopes)
        self.__resource = resource_server_url

    async def verify_token(self, token: str) -> AccessToken | None:
        for expected in self.__tokens:
            if hmac.compare_digest(token, expected):
                return AccessToken(
                    token=token,
                    client_id='static-bearer',
                    scopes=list(self.__scopes),
                    resource=self.__resource,
                )
        return None


class OAuthIntrospectionTokenVerifier(TokenVerifier):
    def __init__(
        self,
        *,
        introspection_url: str,
        http_client: httpx.AsyncClient | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        resource_server_url: str | None = None,
        cache_ttl_seconds: int = 60,
    ) -> None:
        if not introspection_url.strip():
            raise ConfigurationError("auth.mode='oauth_introspection' requires auth.introspection_url.")
        self.__introspection_url = introspection_url.strip()
        self.__http_client = http_client
        self.__auth = (client_id, client_secret) if (client_id and client_secret) else None
        self.__resource_server_url = resource_server_url
        self.__cache_ttl_seconds = max(0, cache_ttl_seconds)
        self.__cache: dict[str, tuple[float, AccessToken]] = {}

    async def verify_token(self, token: str) -> AccessToken | None:
        now = time.time()
        cached = self.__cache.get(token)
        if cached is not None:
            expires_at_cache, access_token = cached
            if now < expires_at_cache:
                return access_token
            self.__cache.pop(token, None)

        data = {'token': token, 'token_type_hint': 'access_token'}
        try:
            if self.__http_client is not None:
                resp = await self.__http_client.post(self.__introspection_url, data=data, auth=self.__auth, timeout=5.0)
            else:
                async with httpx.AsyncClient(timeout=5.0) as transient_client:
                    resp = await transient_client.post(self.__introspection_url, data=data, auth=self.__auth)
        except Exception:
            return None

        if resp.status_code != 200:
            return None

        payload = resp.json()
        if not isinstance(payload, dict) or payload.get('active') is not True:
            return None

        exp_raw = payload.get('exp')
        expires_at = int(exp_raw) if isinstance(exp_raw, int | float) else None
        if expires_at is not None and expires_at <= int(now):
            return None

        scopes = _parse_scopes(payload.get('scope') or payload.get('scp'))
        resource = _extract_matching_resource(payload.get('resource') or payload.get('aud'), self.__resource_server_url)
        client_id = str(payload.get('client_id') or payload.get('azp') or payload.get('sub') or 'oauth-client')
        subject = str(payload['sub']) if payload.get('sub') else None

        access_token = AccessToken(
            token=token,
            client_id=client_id,
            scopes=scopes,
            expires_at=expires_at,
            resource=resource,
            subject=subject,
            claims={k: v for k, v in payload.items() if k in ('iss', 'aud', 'sub', 'azp')},
        )
        if self.__cache_ttl_seconds > 0:
            cache_until = now + self.__cache_ttl_seconds
            if expires_at is not None:
                cache_until = min(cache_until, float(expires_at))
            self.__cache[token] = (cache_until, access_token)
        return access_token


class JwksJwtTokenVerifier(TokenVerifier):
    def __init__(
        self,
        *,
        jwks_url: str,
        issuer_url: str,
        audience: str | None = None,
        algorithms: list[str] | None = None,
    ) -> None:
        if not jwks_url.strip():
            raise ConfigurationError("auth.mode='jwt_jwks' requires auth.jwks_url.")
        self.__jwks_url = jwks_url.strip()
        self.__issuer_url = issuer_url.strip()
        self.__audience = audience.strip() if isinstance(audience, str) and audience.strip() else None
        self.__algorithms = list(algorithms or ['RS256', 'ES256'])
        self.__jwk_client: Any = None

    def _verify_sync(self, token: str) -> dict[str, Any]:
        try:
            import jwt
        except ImportError as exc:
            raise ConfigurationError(
                "auth.mode='jwt_jwks' requires 'PyJWT[crypto]'. Install with `uv sync --extra remote`.",
            ) from exc

        if self.__jwk_client is None:
            self.__jwk_client = jwt.PyJWKClient(self.__jwks_url)

        signing_key = self.__jwk_client.get_signing_key_from_jwt(token)
        decode_kwargs: dict[str, Any] = {
            'key': signing_key.key,
            'algorithms': self.__algorithms,
            'issuer': self.__issuer_url,
            'options': {'verify_aud': self.__audience is not None},
        }
        if self.__audience is not None:
            decode_kwargs['audience'] = self.__audience

        decoded = jwt.decode(token, **decode_kwargs)
        return decoded if isinstance(decoded, dict) else {}

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = await asyncio.to_thread(self._verify_sync, token)
        except ConfigurationError:
            raise
        except Exception:
            return None

        if not claims:
            return None

        exp_raw = claims.get('exp')
        expires_at = int(exp_raw) if isinstance(exp_raw, int | float) else None
        scopes = _parse_scopes(claims.get('scope') or claims.get('scp'))
        client_id = str(claims.get('azp') or claims.get('client_id') or claims.get('sub') or 'jwt-client')
        subject = str(claims['sub']) if claims.get('sub') else None
        resource = _extract_matching_resource(claims.get('aud'), self.__audience)

        return AccessToken(
            token=token,
            client_id=client_id,
            scopes=scopes,
            expires_at=expires_at,
            resource=resource,
            subject=subject,
            claims={k: v for k, v in claims.items() if k in ('iss', 'aud', 'sub', 'azp')},
        )


def build_auth_components(
    auth_cfg: RemoteAuthConfig,
    http_client: httpx.AsyncClient | None = None,
) -> tuple[AuthSettings | None, TokenVerifier | None]:
    if auth_cfg.mode == 'none':
        return None, None

    issuer = auth_cfg.issuer_url or 'https://auth.local'
    resource_url = auth_cfg.resource_server_url

    if auth_cfg.mode in ('oauth_introspection', 'jwt_jwks') and not auth_cfg.issuer_url:
        raise ConfigurationError(f"auth.mode='{auth_cfg.mode}' requires auth.issuer_url.")

    validate_resource = bool(auth_cfg.validate_token_resource and resource_url is not None)
    auth_payload: dict[str, Any] = {
        'issuer_url': issuer,
        'resource_server_url': resource_url,
        'required_scopes': list(auth_cfg.required_scopes),
        'scopes_supported': list(auth_cfg.required_scopes),
        'validate_token_resource': validate_resource if resource_url else None,
    }
    auth_settings = AuthSettings.model_validate(auth_payload)

    if auth_cfg.mode == 'static_bearer':
        verifier: TokenVerifier = StaticBearerTokenVerifier(
            tokens=auth_cfg.bearer_tokens,
            scopes=auth_cfg.required_scopes,
            resource_server_url=resource_url,
        )
        return auth_settings, verifier

    if auth_cfg.mode == 'oauth_introspection':
        verifier = OAuthIntrospectionTokenVerifier(
            introspection_url=auth_cfg.introspection_url or '',
            http_client=http_client,
            client_id=auth_cfg.client_id,
            client_secret=auth_cfg.client_secret,
            resource_server_url=resource_url,
            cache_ttl_seconds=auth_cfg.cache_ttl_seconds,
        )
        return auth_settings, verifier

    verifier = JwksJwtTokenVerifier(
        jwks_url=auth_cfg.jwks_url or '',
        issuer_url=issuer,
        audience=auth_cfg.audience or resource_url,
        algorithms=auth_cfg.algorithms,
    )
    return auth_settings, verifier


def build_transport_security(auth_cfg: RemoteAuthConfig, *, host: str) -> TransportSecuritySettings:
    if auth_cfg.allowed_hosts or auth_cfg.allowed_origins:
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=list(auth_cfg.allowed_hosts),
            allowed_origins=list(auth_cfg.allowed_origins),
            validate_host=bool(auth_cfg.allowed_hosts),
            validate_origin=bool(auth_cfg.allowed_origins),
        )

    is_loopback = host in ('127.0.0.1', 'localhost', '::1')
    if is_loopback:
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=['127.0.0.1:*', 'localhost:*', '[::1]:*'],
            allowed_origins=['http://127.0.0.1:*', 'http://localhost:*', 'http://[::1]:*'],
        )

    # Reverse proxies / cloud load balancers typically enforce Host routing; enable allowed_hosts in config to restrict explicitly.
    return TransportSecuritySettings(enable_dns_rebinding_protection=False)
