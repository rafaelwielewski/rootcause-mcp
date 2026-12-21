from typing import Any

from rootcause_mcp.common.errors import AdapterAuthenticationError, ConfigurationError

AUTH_ERROR_CODES = frozenset(
    {
        'AccessDenied',
        'AccessDeniedException',
        'ExpiredToken',
        'ExpiredTokenException',
        'InvalidClientTokenId',
        'UnrecognizedClientException',
        'UnauthorizedOperation',
    },
)


def extract_aws_error_code(exc: Exception) -> str | None:
    response = getattr(exc, 'response', None)
    if isinstance(response, dict):
        err = response.get('Error')
        if isinstance(err, dict):
            code = err.get('Code')
            if isinstance(code, str) and code:
                return code
    return None


def is_aws_auth_error(exc: Exception) -> bool:
    code = extract_aws_error_code(exc)
    if code in AUTH_ERROR_CODES:
        return True
    cls_name = type(exc).__name__
    return cls_name in ('NoCredentialsError', 'PartialCredentialsError', 'TokenRetrievalError', 'UnauthorizedSSOTokenError')


def build_boto3_clients(
    *,
    backend_name: str,
    region: str,
    profile_name: str | None = None,
    role_arn: str | None = None,
    endpoint_url: str | None = None,
    timeout_seconds: float = 8.0,
) -> tuple[Any, Any]:
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise ConfigurationError(
            "AWS CloudWatch adapter requires 'boto3'. Install with `uv sync --extra aws`.",
        ) from exc

    session_kwargs: dict[str, Any] = {'region_name': region}
    if profile_name:
        session_kwargs['profile_name'] = profile_name

    session = boto3.Session(**session_kwargs)
    if role_arn:
        try:
            sts = session.client('sts', region_name=region, endpoint_url=endpoint_url)
            assumed = sts.assume_role(RoleArn=role_arn, RoleSessionName='rootcause-mcp-readonly')
            creds = assumed['Credentials']
            session = boto3.Session(
                aws_access_key_id=creds['AccessKeyId'],
                aws_secret_access_key=creds['SecretAccessKey'],
                aws_session_token=creds['SessionToken'],
                region_name=region,
            )
        except Exception as exc:
            raise AdapterAuthenticationError(
                backend_name,
                f"Failed to assume read-only IAM role '{role_arn}': {exc}",
            ) from exc

    boto_cfg = Config(
        connect_timeout=min(timeout_seconds, 5.0),
        read_timeout=timeout_seconds,
        retries={'max_attempts': 2, 'mode': 'standard'},
    )
    client_kwargs: dict[str, Any] = {'config': boto_cfg}
    if endpoint_url:
        client_kwargs['endpoint_url'] = endpoint_url

    logs_client = session.client('logs', **client_kwargs)
    cw_client = session.client('cloudwatch', **client_kwargs)
    return logs_client, cw_client
