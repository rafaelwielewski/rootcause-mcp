from datetime import datetime, timedelta, UTC

from rootcause_mcp.common.enums import Severity
from rootcause_mcp.domain.services.log_template_service import LogTemplateService
from tests.fixtures.stubs import log_entry_stub


def test_should_extract_trace_id_severity_and_version_from_plain_text_logs() -> None:
    # Given
    sut = LogTemplateService()
    msg_kv = (
        '[ERROR] PaymentSigningKeyError: Missing PAYMENT_SIGNING_KEY_V2 in v1.4.2 '
        '(order_id=9821) [trace_id=4bf92f3577b34da6a3ce929d0e0e4736]'
    )
    msg_short_trace = '[WARNING] Upstream retry 2 after 1250ms [trace: 1a2b3c4d...]'
    msg_cloud_trace = 'level=CRITICAL request aborted projects/demo-proj/traces/abcdef0123456789abcdef0123456789'

    # When / Then
    assert sut.extract_trace_id(msg_kv) == '4bf92f3577b34da6a3ce929d0e0e4736'
    assert sut.extract_trace_id(msg_short_trace) == '1a2b3c4d'
    assert sut.extract_trace_id(msg_cloud_trace) == 'abcdef0123456789abcdef0123456789'
    assert sut.extract_trace_id('plain line without trace') is None

    assert sut.extract_severity(msg_kv) == Severity.ERROR
    assert sut.extract_severity(msg_short_trace) == Severity.WARNING
    assert sut.extract_severity(msg_cloud_trace) == Severity.CRITICAL
    assert sut.extract_severity('ordinary message') == Severity.INFO
    assert sut.extract_version(msg_kv) == 'v1.4.2'


def test_should_normalize_variable_tokens_and_group_matching_error_logs() -> None:
    # Given
    sut = LogTemplateService()
    base_time = datetime(2026, 6, 15, 14, 0, 0, tzinfo=UTC)
    first_err = log_entry_stub(
        timestamp=base_time,
        severity=Severity.ERROR,
        message=(
            '[ERROR] PaymentSigningKeyError: Missing key in v1.4.2 order_id=1001 after 45ms '
            'from 10.0.1.24 [trace_id=11112222333344445555666677778888]\nTraceback line 1\nTraceback line 2'
        ),
        trace_id=None,
        template=None,
    )
    second_err = log_entry_stub(
        timestamp=base_time + timedelta(minutes=2),
        severity=Severity.CRITICAL,
        message=(
            '[ERROR] PaymentSigningKeyError: Missing key in v1.4.2 order_id=9999 after 120ms '
            'from 10.0.9.88 [trace_id=aaaabbbbccccddddeeeeffff00001111]'
        ),
        trace_id=None,
        template=None,
    )
    ignored_info = log_entry_stub(
        timestamp=base_time,
        severity=Severity.INFO,
        message='[INFO] Order processed order_id=5000',
    )

    # When
    groups = sut.group_error_logs([first_err, second_err, ignored_info])

    # Then
    assert len(groups) == 1
    grouped = groups[0]
    assert grouped.count == 2
    assert grouped.severity == Severity.CRITICAL
    assert grouped.release == 'v1.4.2'
    assert grouped.first_seen == base_time
    assert grouped.last_seen == base_time + timedelta(minutes=2)
    assert grouped.sample_trace_id == '11112222333344445555666677778888'
    assert grouped.sample_stacktrace == 'Traceback line 1\nTraceback line 2'
    assert 'PaymentSigningKeyError' in grouped.title
    assert '<ID>' in grouped.template
    assert '<IP>' in grouped.template


def test_should_group_python_tracebacks_by_final_exception_line_while_preserving_stacktrace() -> None:
    # Given
    sut = LogTemplateService()
    tb_key_1 = (
        'Traceback (most recent call last):\n'
        '  File "/app/services/billing.py", line 42, in charge\n'
        "    return data['merchant_id']\n"
        "KeyError: 'merchant_id' for order_id=1111"
    )
    tb_key_2 = (
        'Traceback (most recent call last):\n'
        '  File "/app/services/billing.py", line 42, in charge\n'
        "    return data['merchant_id']\n"
        "KeyError: 'merchant_id' for order_id=9999"
    )
    tb_zero = (
        'Traceback (most recent call last):\n'
        '  File "/app/services/shipping.py", line 18, in ratio\n'
        '    return total / weight\n'
        'ZeroDivisionError: float division by zero'
    )

    entries = [
        log_entry_stub(severity=Severity.ERROR, message=tb_key_1, template=None),
        log_entry_stub(severity=Severity.ERROR, message=tb_key_2, template=None),
        log_entry_stub(severity=Severity.ERROR, message=tb_zero, template=None),
    ]

    # When
    groups = sut.group_error_logs(entries)

    # Then
    assert len(groups) == 2
    assert groups[0].count == 2
    assert 'KeyError' in groups[0].title
    assert 'Traceback (most recent call last):' not in groups[0].title
    assert groups[0].sample_stacktrace is not None
    assert 'billing.py' in groups[0].sample_stacktrace

    assert groups[1].count == 1
    assert 'ZeroDivisionError' in groups[1].title
    assert groups[1].sample_stacktrace is not None
    assert 'shipping.py' in groups[1].sample_stacktrace
