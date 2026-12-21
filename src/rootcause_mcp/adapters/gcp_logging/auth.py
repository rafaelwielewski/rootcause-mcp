import asyncio
import subprocess
import time
from collections.abc import Awaitable, Callable
from typing import Any

from rootcause_mcp.common.errors import AdapterAuthenticationError, ConfigurationError

CLOUD_LOGGING_READ_SCOPE = 'https://www.googleapis.com/auth/logging.read'
TokenProvider = Callable[[], Awaitable[str]]


class StaticTokenProvider:
    def __init__(self, token: str) -> None:
        cleaned = token.strip()
        if not cleaned:
            raise ConfigurationError('GCP auth_token cannot be empty when explicitly provided.')
        self.__token = cleaned

    async def __call__(self) -> str:
        return self.__token


class GcloudCliTokenProvider:
    def __init__(
        self,
        *,
        backend_name: str,
        account: str,
        cache_ttl_seconds: int = 3000,
    ) -> None:
        cleaned = account.strip()
        if not cleaned:
            raise ConfigurationError('GCP gcloud_account cannot be empty when explicitly provided.')
        self.__backend_name = backend_name
        self.__account = cleaned
        self.__cache_ttl_seconds = max(60, cache_ttl_seconds)
        self.__cached_token: str | None = None
        self.__expires_at: float = 0.0
        self.__lock = asyncio.Lock()

    def _fetch_token_sync(self) -> str:
        proc = subprocess.run(
            ['gcloud', 'auth', 'print-access-token', f'--account={self.__account}'],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()[:300]
            raise AdapterAuthenticationError(
                self.__backend_name,
                f"Failed to print access token for gcloud account '{self.__account}': {err}",
            )
        token = proc.stdout.strip()
        if not token:
            raise AdapterAuthenticationError(
                self.__backend_name,
                f"gcloud returned an empty access token for account '{self.__account}'.",
            )
        return token

    async def __call__(self) -> str:
        async with self.__lock:
            now = time.monotonic()
            if self.__cached_token is not None and now < self.__expires_at:
                return self.__cached_token
            try:
                token = await asyncio.to_thread(self._fetch_token_sync)
            except AdapterAuthenticationError:
                raise
            except Exception as exc:
                raise AdapterAuthenticationError(
                    self.__backend_name,
                    f"Failed to invoke gcloud CLI for account '{self.__account}': {exc}",
                ) from exc
            self.__cached_token = token
            self.__expires_at = now + self.__cache_ttl_seconds
            return token


class GoogleAuthTokenProvider:
    def __init__(
        self,
        *,
        backend_name: str,
        scopes: tuple[str, ...] = (CLOUD_LOGGING_READ_SCOPE,),
        impersonate_service_account: str | None = None,
    ) -> None:
        self.__backend_name = backend_name
        self.__scopes = scopes
        self.__impersonate_service_account = impersonate_service_account
        self.__credentials: Any = None
        self.__lock = asyncio.Lock()

    def _load_and_refresh_sync(self) -> str:
        try:
            import google.auth
            from google.auth import impersonated_credentials
            from google.auth.transport.requests import Request
        except ImportError as exc:
            raise ConfigurationError(
                "GCP ADC authentication requires 'google-auth'. Install with `uv sync --extra gcp` or provide `auth_token`.",
            ) from exc

        if self.__credentials is None:
            creds, _ = google.auth.default(scopes=list(self.__scopes))
            if self.__impersonate_service_account:
                creds = impersonated_credentials.Credentials(
                    source_credentials=creds,
                    target_principal=self.__impersonate_service_account,
                    target_scopes=list(self.__scopes),
                )
            self.__credentials = creds

        if not self.__credentials.valid or not self.__credentials.token:
            self.__credentials.refresh(Request())

        token = self.__credentials.token
        if not isinstance(token, str) or not token:
            raise AdapterAuthenticationError(self.__backend_name, 'Google Auth returned an empty access token.')
        return token

    async def __call__(self) -> str:
        async with self.__lock:
            try:
                return await asyncio.to_thread(self._load_and_refresh_sync)
            except (ConfigurationError, AdapterAuthenticationError):
                raise
            except Exception as exc:
                raise AdapterAuthenticationError(
                    self.__backend_name,
                    f'Failed to acquire Google Cloud read-only access token: {exc}',
                ) from exc
