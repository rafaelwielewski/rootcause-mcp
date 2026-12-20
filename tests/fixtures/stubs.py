from datetime import datetime, timedelta, UTC
from typing import Any

from rootcause_mcp.common.enums import AdapterCapability, AlertState, HealthStatus, MetricKind, Severity, SpanStatus
from rootcause_mcp.domain.entities.alert import AlertItem
from rootcause_mcp.domain.entities.deployment import DeploymentEvent
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.entities.evidence import EvidenceRef
from rootcause_mcp.domain.entities.investigation import WindowOverview
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.entities.metric import BaselineComparison, MetricPoint, MetricSeries
from rootcause_mcp.domain.entities.service import BackendBinding, ServiceDescriptor
from rootcause_mcp.domain.entities.trace import BottleneckSpan, SpanNode, TraceSummary

DEFAULT_NOW = datetime(2026, 6, 15, 14, 30, 0, tzinfo=UTC)


def evidence_ref_stub(**overrides: Any) -> EvidenceRef:
    payload: dict[str, Any] = {
        'backend': 'local_lgtm',
        'timestamp': DEFAULT_NOW,
        'evidence_id': 'ev-1001',
        'deep_link': 'http://localhost:3000/explore',
    }
    payload.update(overrides)
    return EvidenceRef(**payload)


def log_entry_stub(**overrides: Any) -> LogEntry:
    payload: dict[str, Any] = {
        'timestamp': DEFAULT_NOW,
        'service': 'checkout-service',
        'backend': 'local_lgtm',
        'severity': Severity.ERROR,
        'message': '[ERROR] PaymentGatewayTimeout: upstream timed out after 4000ms [trace_id=4bf92f3577b34da6a3ce929d0e0e4736]',
        'trace_id': '4bf92f3577b34da6a3ce929d0e0e4736',
        'evidence': evidence_ref_stub(),
    }
    payload.update(overrides)
    return LogEntry(**payload)


def error_group_stub(**overrides: Any) -> ErrorGroup:
    payload: dict[str, Any] = {
        'fingerprint': 'fp-timeout-01',
        'service': 'checkout-service',
        'backend': 'local_lgtm',
        'title': 'PaymentGatewayTimeout: upstream timed out',
        'template': '[ERROR] PaymentGatewayTimeout: upstream timed out after <NUM>ms [trace_id=<HEX>]',
        'count': 14,
        'first_seen': DEFAULT_NOW - timedelta(minutes=25),
        'last_seen': DEFAULT_NOW,
        'severity': Severity.ERROR,
        'release': 'v1.4.2',
        'sample_message': '[ERROR] PaymentGatewayTimeout: upstream timed out after 4000ms [trace_id=4bf92f3577b34da6a3ce929d0e0e4736]',
        'sample_trace_id': '4bf92f3577b34da6a3ce929d0e0e4736',
        'evidence': evidence_ref_stub(),
    }
    payload.update(overrides)
    return ErrorGroup(**payload)


def metric_series_stub(**overrides: Any) -> MetricSeries:
    points = [
        MetricPoint(timestamp=DEFAULT_NOW - timedelta(minutes=10), value=0.12),
        MetricPoint(timestamp=DEFAULT_NOW - timedelta(minutes=5), value=0.18),
        MetricPoint(timestamp=DEFAULT_NOW, value=0.21),
    ]
    payload: dict[str, Any] = {
        'service': 'checkout-service',
        'backend': 'local_lgtm',
        'metric_kind': MetricKind.ERROR_RATE,
        'metric_name': 'http_server_error_ratio',
        'unit': 'ratio',
        'points': points,
        'summary_avg': 0.17,
        'summary_max': 0.21,
        'summary_latest': 0.21,
        'baseline': BaselineComparison.compute(previous_avg=0.01, current_avg=0.17),
        'evidence': evidence_ref_stub(),
    }
    payload.update(overrides)
    return MetricSeries(**payload)


def trace_summary_stub(**overrides: Any) -> TraceSummary:
    span = SpanNode(
        span_id='00f067aa0ba902b7',
        service='checkout-service',
        operation='POST /checkout',
        start_time=DEFAULT_NOW - timedelta(seconds=4),
        duration_ms=4120.0,
        status=SpanStatus.ERROR,
        error_message='PaymentGatewayTimeout',
    )
    bottleneck = BottleneckSpan(
        span_id='00f067aa0ba902b7',
        service='checkout-service',
        operation='POST /checkout',
        duration_ms=4120.0,
        share_of_trace_pct=100.0,
        is_error=True,
        error_message='PaymentGatewayTimeout',
    )
    payload: dict[str, Any] = {
        'trace_id': '4bf92f3577b34da6a3ce929d0e0e4736',
        'backend': 'local_lgtm',
        'root_service': 'checkout-service',
        'root_operation': 'POST /checkout',
        'start_time': DEFAULT_NOW - timedelta(seconds=4),
        'duration_ms': 4120.0,
        'span_count': 1,
        'error_count': 1,
        'services_involved': ['checkout-service'],
        'bottlenecks': [bottleneck],
        'spans': [span],
        'correlated_logs': [log_entry_stub()],
        'evidence': evidence_ref_stub(),
    }
    payload.update(overrides)
    return TraceSummary(**payload)


def deployment_event_stub(**overrides: Any) -> DeploymentEvent:
    payload: dict[str, Any] = {
        'deployment_id': 'dep-42',
        'service': 'checkout-service',
        'backend': 'local_lgtm',
        'version': 'v1.4.2',
        'deployed_at': DEFAULT_NOW - timedelta(minutes=30),
        'environment': 'production',
        'actor': 'ci-bot',
        'commit_sha': '9f8e7d6',
        'summary': 'Deploy checkout-service v1.4.2',
        'evidence': evidence_ref_stub(),
    }
    payload.update(overrides)
    return DeploymentEvent(**payload)


def alert_item_stub(**overrides: Any) -> AlertItem:
    payload: dict[str, Any] = {
        'alert_id': 'al-01',
        'name': 'CheckoutHighErrorRate',
        'service': 'checkout-service',
        'backend': 'local_lgtm',
        'state': AlertState.FIRING,
        'severity': Severity.CRITICAL,
        'triggered_at': DEFAULT_NOW - timedelta(minutes=20),
        'summary': '5xx error ratio above 5%',
        'metric_name': 'http_server_error_ratio',
        'threshold': 0.05,
        'current_value': 0.21,
        'evidence': evidence_ref_stub(),
    }
    payload.update(overrides)
    return AlertItem(**payload)


def service_descriptor_stub(**overrides: Any) -> ServiceDescriptor:
    capabilities = [
        AdapterCapability.LOGS,
        AdapterCapability.ERRORS,
        AdapterCapability.METRICS,
        AdapterCapability.TRACES,
        AdapterCapability.DEPLOYMENTS,
    ]
    binding = BackendBinding(
        backend='local_lgtm',
        backend_type='lgtm',
        service_selector='checkout-service',
        capabilities=capabilities,
    )
    payload: dict[str, Any] = {
        'name': 'checkout-service',
        'environment': 'production',
        'description': 'Order checkout and payment authorization.',
        'backends': [binding],
        'capabilities': capabilities,
    }
    payload.update(overrides)
    return ServiceDescriptor(**payload)


def window_overview_stub(**overrides: Any) -> WindowOverview:
    payload: dict[str, Any] = {
        'service': 'checkout-service',
        'environment': 'production',
        'window_start': DEFAULT_NOW - timedelta(hours=1),
        'window_end': DEFAULT_NOW,
        'status': HealthStatus.CRITICAL,
        'headline': '14 errors after deployment v1.4.2',
        'error_count': 14,
        'top_errors': [error_group_stub()],
        'key_metrics': [metric_series_stub()],
        'recent_deployments': [deployment_event_stub()],
        'active_alerts': [alert_item_stub()],
        'sample_trace_ids': ['4bf92f3577b34da6a3ce929d0e0e4736'],
        'backends_queried': ['local_lgtm'],
    }
    payload.update(overrides)
    return WindowOverview(**payload)
