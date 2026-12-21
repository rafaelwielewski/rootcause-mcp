from datetime import datetime, timedelta, UTC

from rootcause_mcp.common.enums import Severity
from rootcause_mcp.common.settings import NoiseFilterConfig
from rootcause_mcp.domain.services.log_template_service import LogTemplateService
from rootcause_mcp.domain.services.noise_filter_service import NoiseFilterService
from tests.fixtures.stubs import error_group_stub, log_entry_stub


def test_should_drop_info_healthchecks_preserve_error_healthchecks_redact_secrets_and_deduplicate() -> None:
    # Given
    cfg = NoiseFilterConfig(
        min_severity=Severity.INFO,
        drop_patterns=[r'GET /health'],
        redact_patterns=[
            r'(?i)(authorization:\s*bearer\s+)[A-Za-z0-9._\-]+',
            r'sk_live_[A-Za-z0-9]+',
        ],
        deduplicate_templates=True,
    )
    sut = NoiseFilterService(config=cfg, template_service=LogTemplateService())
    base_ts = datetime(2026, 6, 15, 14, 0, 0, tzinfo=UTC)

    debug_log = log_entry_stub(timestamp=base_ts, severity=Severity.DEBUG, message='[DEBUG] SQL query trace')
    noisy_health = log_entry_stub(timestamp=base_ts, severity=Severity.INFO, message='[INFO] GET /health 200 OK')
    failing_health = log_entry_stub(timestamp=base_ts, severity=Severity.ERROR, message='[ERROR] GET /health 500 DB down')
    secret_log_1 = log_entry_stub(
        timestamp=base_ts + timedelta(seconds=5),
        severity=Severity.ERROR,
        message='[ERROR] Gateway rejected Authorization: Bearer eyJhbGciOiJIUzI1NiJ9 key=sk_live_998877 order_id=1001',
        trace_id=None,
        attributes={'db_password': 'super-secret-value', 'header': 'Authorization: Bearer secret123', 'retries': 2},
    )
    secret_log_2 = log_entry_stub(
        timestamp=base_ts + timedelta(seconds=10),
        severity=Severity.ERROR,
        message='[ERROR] Gateway rejected Authorization: Bearer eyJOTHERTOKEN key=sk_live_112233 order_id=1002',
        trace_id='4bf92f3577b34da6a3ce929d0e0e4736',
    )

    # When
    filtered = sut.filter_logs([debug_log, noisy_health, failing_health, secret_log_1, secret_log_2])
    with_noise_no_dedup = sut.filter_logs(
        [noisy_health, secret_log_1, secret_log_2],
        include_noise=True,
        deduplicate=False,
    )
    sanitized_group = sut.sanitize_error_group(
        error_group_stub(
            sample_message='Failed with sk_live_554433',
            sample_stacktrace='Header Authorization: Bearer tok_abc',
        ),
    )

    # Then
    assert filtered.dropped_noise_count == 2
    assert filtered.deduplicated_count == 1
    assert len(filtered.entries) == 2

    deduped_gateway = filtered.entries[0]
    assert deduped_gateway.repeat_count == 2
    assert deduped_gateway.trace_id == '4bf92f3577b34da6a3ce929d0e0e4736'
    assert 'eyJ' not in deduped_gateway.message
    assert 'sk_live_' not in deduped_gateway.message
    assert '[REDACTED]' in deduped_gateway.message

    raw_redacted = [e for e in with_noise_no_dedup.entries if e.attributes.get('retries') == 2][0]
    assert raw_redacted.attributes['db_password'] == '[REDACTED]'
    assert 'secret123' not in raw_redacted.attributes['header']
    assert len(with_noise_no_dedup.entries) == 3

    assert 'sk_live_' not in sanitized_group.sample_message
    assert sanitized_group.sample_stacktrace is not None
    assert 'tok_abc' not in sanitized_group.sample_stacktrace


def test_should_redact_python_dict_and_json_header_secrets_with_default_config() -> None:
    # Given
    sut = NoiseFilterService(config=NoiseFilterConfig(), template_service=LogTemplateService())
    python_headers = "Headers({'authorization': 'Bearer eyJhbGciOiJIUzI1NiJ9', 'cookie': 'session=abc123', 'host': 'api.example.com'})"
    json_headers = '{"x-api-key": "sk_live_secret999", "x-auth-token": "tok_xyz", "user": "alice"}'

    # When
    redacted_py = sut.redact_text(python_headers)
    redacted_json = sut.redact_text(json_headers)

    # Then
    assert 'eyJhbGciOiJIUzI1NiJ9' not in redacted_py
    assert 'session=abc123' not in redacted_py
    assert "'authorization': '[REDACTED]'" in redacted_py
    assert "'cookie': '[REDACTED]'" in redacted_py
    assert 'api.example.com' in redacted_py

    assert 'sk_live_secret999' not in redacted_json
    assert 'tok_xyz' not in redacted_json
    assert '"x-api-key": "[REDACTED]"' in redacted_json
    assert '"user": "alice"' in redacted_json
