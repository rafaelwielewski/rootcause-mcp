import logging

from rootcause_mcp.common.enums import Severity
from rootcause_mcp.common.errors import (
    AdapterAuthenticationError,
    AdapterQueryError,
    AdapterTimeoutError,
    BackendNotFoundError,
    RootcauseError,
    ServiceNotFoundError,
    TraceNotFoundError,
    UnsupportedCapabilityError,
)
from rootcause_mcp.common.log import configure_stderr_logger


def test_should_normalize_and_rank_severities_when_given_aliases_or_missing_values() -> None:
    # Given
    warn_alias = 'WARN'
    fatal_alias = 'fatal'
    unknown_value = 'mystery'

    # When
    parsed_warn = Severity.from_raw(warn_alias)
    parsed_fatal = Severity.from_raw(fatal_alias)
    parsed_unknown = Severity.from_raw(unknown_value, default=Severity.DEBUG)
    parsed_none = Severity.from_raw(None)

    # Then
    assert parsed_warn == Severity.WARNING
    assert parsed_fatal == Severity.CRITICAL
    assert parsed_unknown == Severity.DEBUG
    assert parsed_none == Severity.INFO
    assert Severity.ERROR.meets_threshold(Severity.WARNING) is True
    assert Severity.INFO.meets_threshold(Severity.ERROR) is False


def test_should_populate_structured_fields_when_constructing_domain_and_adapter_exceptions() -> None:
    # Given / When
    custom_root = RootcauseError('custom failure', code='custom_code')
    missing_svc = ServiceNotFoundError('payments-api')
    missing_backend = BackendNotFoundError('loki-east')
    missing_trace = TraceNotFoundError('abc123')
    unsupported = UnsupportedCapabilityError('sentry-main', 'metrics')
    timeout = AdapterTimeoutError('loki-east', 'timed out after 8s')
    auth_err = AdapterAuthenticationError('sentry-main', '401 unauthorized')
    query_err = AdapterQueryError('tempo-main', 'bad status 500')

    # Then
    assert custom_root.code == 'custom_code'
    assert missing_svc.service == 'payments-api'
    assert missing_backend.backend == 'loki-east'
    assert missing_trace.trace_id == 'abc123'
    assert unsupported.backend == 'sentry-main'
    assert unsupported.capability == 'metrics'
    assert '[loki-east]' in str(timeout)
    assert auth_err.code == 'adapter_authentication_error'
    assert query_err.code == 'adapter_query_error'


def test_should_configure_stderr_logger_without_duplicating_handlers_when_called_repeatedly() -> None:
    # Given / When
    configured = configure_stderr_logger('INFO')
    handler_count = len(configured.handlers)
    configured_again = configure_stderr_logger('DEBUG')

    # Then
    assert configured is configured_again
    assert len(configured_again.handlers) == handler_count
    assert configured_again.level == logging.DEBUG
    assert configured_again.propagate is False
