import json
import sys
import types
from datetime import datetime, timedelta, UTC
from typing import Any

import httpx
import pytest
from mcp.client import Client

from rootcause_mcp.adapters.aws_cloudwatch.adapter import AwsCloudWatchAdapter
from rootcause_mcp.adapters.aws_cloudwatch.session import build_boto3_clients
from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.enums import AdapterCapability, AlertState, MetricKind, Severity
from rootcause_mcp.common.errors import (
    AdapterAuthenticationError,
    AdapterQueryError,
    ConfigurationError,
    UnsupportedCapabilityError,
)
from rootcause_mcp.common.settings import AppConfig, BackendConfig, ServiceBackendBindingConfig, ServiceConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import AlertQuery, ErrorGroupQuery, LogQuery, MetricQuery
from rootcause_mcp.presentation.mcp.server import create_mcp_server


class FakeClientError(Exception):
    def __init__(self, code: str, message: str = 'aws error') -> None:
        super().__init__(f'{code}: {message}')
        self.response = {'Error': {'Code': code, 'Message': message}}


class FakeLogsClient:
    def __init__(self, *, fail_connectivity: Exception | None = None, fail_query: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.__fail_connectivity = fail_connectivity
        self.__fail_query = fail_query

    def describe_log_groups(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({'op': 'describe_log_groups', 'kwargs': kwargs})
        if self.__fail_connectivity is not None:
            raise self.__fail_connectivity
        return {'logGroups': [{'logGroupName': '/aws/lambda/ledger-worker'}]}

    def filter_log_events(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({'op': 'filter_log_events', 'kwargs': kwargs})
        if self.__fail_query is not None:
            raise self.__fail_query

        log_group = kwargs['logGroupName']
        ts_base = int(datetime(2026, 6, 15, 14, 25, 0, tzinfo=UTC).timestamp() * 1000)

        if log_group == '/aws/lambda/missing-fn':
            raise FakeClientError('ResourceNotFoundException', 'The specified log group does not exist.')

        if log_group == '/aws/apigateway/payments-prod':
            return {
                'events': [
                    {
                        'eventId': 'apigw-1',
                        'timestamp': ts_base,
                        'logStreamName': 'stage/prod',
                        'message': json.dumps(
                            {
                                'requestId': 'aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb',
                                'httpMethod': 'POST',
                                'resourcePath': '/v1/transfers',
                                'status': '504',
                                'responseLatency': 29010,
                                'integrationErrorMessage': 'Endpoint request timed out',
                            },
                        ),
                    },
                    {
                        'eventId': 'apigw-2',
                        'timestamp': ts_base - 1000,
                        'logStreamName': 'stage/prod',
                        'message': json.dumps(
                            {
                                'requestId': 'cccccccc-1111-2222-3333-dddddddddddd',
                                'httpMethod': 'GET',
                                'resourcePath': '/v1/balance',
                                'status': '429',
                                'responseLatency': 12,
                            },
                        ),
                    },
                ],
            }

        if kwargs.get('nextToken') == 'page-2':
            return {
                'events': [
                    {
                        'eventId': 'lam-3',
                        'timestamp': ts_base - 4000,
                        'logStreamName': '2026/06/15/[$LATEST]abc',
                        'message': json.dumps(
                            {
                                'errorType': 'DynamoDBThrottlingError',
                                'errorMessage': 'ProvisionedThroughputExceededException on table ledger_entries',
                                'xray_trace_id': 'Root=1-666d9f10-11223344556677889900aabb',
                            },
                        ),
                    },
                ],
            }

        return {
            'events': [
                {
                    'eventId': 'lam-1',
                    'timestamp': ts_base - 500,
                    'logStreamName': '2026/06/15/[$LATEST]abc',
                    'message': (
                        '2026-06-15T14:24:59Z aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb '
                        'Task timed out after 30.00 seconds RequestId: aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb'
                    ),
                },
                {
                    'eventId': 'lam-2',
                    'timestamp': ts_base - 2000,
                    'logStreamName': '2026/06/15/[$LATEST]abc',
                    'message': '[INFO] Started processing batch_id=42 RequestId: eeeeeeee-1111-2222-3333-ffffffffffff',
                },
            ],
            'nextToken': 'page-2',
        }


class FakeCloudWatchClient:
    def __init__(self, *, fail_metrics: Exception | None = None, fail_alarms: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.__fail_metrics = fail_metrics
        self.__fail_alarms = fail_alarms

    def get_metric_data(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({'op': 'get_metric_data', 'kwargs': kwargs})
        if self.__fail_metrics is not None:
            raise self.__fail_metrics

        t1 = datetime(2026, 6, 15, 14, 20, 0, tzinfo=UTC)
        t2 = datetime(2026, 6, 15, 14, 21, 0, tzinfo=UTC)
        results: list[dict[str, Any]] = []
        for q in kwargs['MetricDataQueries']:
            metric_name = q['MetricStat']['Metric']['MetricName']
            if metric_name in ('Invocations', 'Count'):
                values = [120.0, 240.0]
            elif metric_name in ('Errors', '5XXError'):
                values = [6.0, 24.0]
            elif metric_name in ('Duration', 'Latency'):
                values = [420.0, 1850.0]
            else:
                values = [2.0, 5.0]
            results.append({'Id': q['Id'], 'Timestamps': [t1, t2], 'Values': values})
        return {'MetricDataResults': results}

    def describe_alarms(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({'op': 'describe_alarms', 'kwargs': kwargs})
        if self.__fail_alarms is not None:
            raise self.__fail_alarms

        return {
            'MetricAlarms': [
                {
                    'AlarmName': 'ledger-worker-high-errors',
                    'AlarmArn': 'arn:aws:cloudwatch:us-east-1:123456789012:alarm:ledger-worker-high-errors',
                    'StateValue': 'ALARM',
                    'StateReason': 'Threshold Crossed: 24 errors in 1 minute exceeded threshold 5.0',
                    'StateUpdatedTimestamp': datetime(2026, 6, 15, 14, 24, 0, tzinfo=UTC),
                    'MetricName': 'Errors',
                    'Threshold': 5.0,
                },
                {
                    'AlarmName': 'ledger-worker-latency-ok',
                    'AlarmArn': 'arn:aws:cloudwatch:us-east-1:123456789012:alarm:ledger-worker-latency-ok',
                    'StateValue': 'OK',
                    'StateReason': 'Within threshold',
                    'StateUpdatedTimestamp': datetime(2026, 6, 15, 14, 10, 0, tzinfo=UTC),
                    'MetricName': 'Duration',
                    'Threshold': 3000.0,
                },
            ],
        }


def _window() -> TimeWindow:
    end = datetime(2026, 6, 15, 14, 30, 0, tzinfo=UTC)
    return TimeWindow(start=end - timedelta(minutes=30), end=end)


async def test_should_query_lambda_logs_api_gateway_access_logs_metrics_and_alarms() -> None:
    # Given
    logs_fake = FakeLogsClient()
    cw_fake = FakeCloudWatchClient()
    backend_cfg = BackendConfig(type='aws_cloudwatch', options={'region': 'us-east-1'})
    window = _window()

    async with httpx.AsyncClient() as http_client:
        adapter = AwsCloudWatchAdapter(
            name='aws_prod',
            config=backend_cfg,
            http_client=http_client,
            logs_client=logs_fake,
            cloudwatch_client=cw_fake,
        )

        # When
        healthy = await adapter.check_connectivity()
        logs = await adapter.query_logs(
            LogQuery(
                service='ledger-worker',
                service_selector='ledger-worker',
                window=window,
                limit=20,
                binding_options={'access_log_group': '/aws/apigateway/payments-prod'},
            ),
        )
        errors = await adapter.query_error_groups(
            ErrorGroupQuery(
                service='ledger-worker',
                service_selector='ledger-worker',
                window=window,
                binding_options={'access_log_group': '/aws/apigateway/payments-prod'},
            ),
        )
        metrics = await adapter.query_metrics(
            MetricQuery(
                service='ledger-worker',
                service_selector='ledger-worker',
                window=window,
                metric_kinds=[MetricKind.REQUEST_RATE, MetricKind.ERROR_RATE, MetricKind.LATENCY_P95, MetricKind.THROTTLES],
            ),
        )
        firing_alerts = await adapter.list_alerts(
            AlertQuery(service='ledger-worker', service_selector='ledger-worker', window=window, only_firing=True),
        )
        all_alerts = await adapter.list_alerts(
            AlertQuery(service='ledger-worker', service_selector='ledger-worker', window=window, only_firing=False),
        )

    # Then
    assert adapter.backend_type == 'aws_cloudwatch'
    assert adapter.capabilities == frozenset(
        {AdapterCapability.LOGS, AdapterCapability.ERRORS, AdapterCapability.METRICS, AdapterCapability.ALERTS},
    )
    assert healthy is True
    assert len(logs) == 5
    # API Gateway 504 access log parsed with ERROR severity and requestId correlation
    assert logs[0].severity == Severity.ERROR
    assert 'POST /v1/transfers -> HTTP 504' in logs[0].message
    assert logs[0].trace_id == 'aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb'
    # Lambda timeout inferred as ERROR and shares the same RequestId
    assert logs[1].severity == Severity.ERROR
    assert 'Task timed out' in logs[1].message
    assert logs[1].trace_id == 'aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb'
    # API Gateway 429 parsed as WARNING
    assert logs[2].severity == Severity.WARNING
    # Structured Lambda error extracts X-Ray trace ID tail
    assert logs[4].severity == Severity.ERROR
    assert logs[4].trace_id == '11223344556677889900aabb'
    assert 'DynamoDBThrottlingError' in logs[4].message

    assert len(errors) == 3

    by_kind = {m.metric_kind: m for m in metrics}
    assert by_kind[MetricKind.REQUEST_RATE].points[0].value == 2.0  # 120 / 60s
    assert by_kind[MetricKind.ERROR_RATE].points[1].value == 0.1  # 24 / 240
    assert by_kind[MetricKind.LATENCY_P95].summary_max == 1850.0
    assert by_kind[MetricKind.THROTTLES].summary_max == 5.0

    assert len(firing_alerts) == 1
    assert firing_alerts[0].state == AlertState.FIRING
    assert firing_alerts[0].name == 'ledger-worker-high-errors'
    assert len(all_alerts) == 2


async def test_should_support_logs_only_aws_configuration_and_graceful_degradation_on_partial_access_denied() -> None:
    # Given: (1) a Lambda-logs-only backend (metrics & alerts disabled), and (2) an adapter where alarms raise AccessDenied.
    logs_fake = FakeLogsClient()
    cw_denied = FakeCloudWatchClient(fail_alarms=FakeClientError('AccessDenied', 'Not authorized for DescribeAlarms'))

    logs_only_cfg = BackendConfig(
        type='aws_cloudwatch',
        options={'region': 'us-east-1', 'enable_metrics': False, 'enable_alerts': False},
    )
    async with httpx.AsyncClient() as http_client:
        logs_only_adapter = AwsCloudWatchAdapter(
            name='aws_lambda_only',
            config=logs_only_cfg,
            http_client=http_client,
            logs_client=logs_fake,
            cloudwatch_client=cw_denied,
        )

        # When / Then: logs-only adapter declares only LOGS and ERRORS and rejects metrics/alerts cleanly
        assert logs_only_adapter.capabilities == frozenset({AdapterCapability.LOGS, AdapterCapability.ERRORS})
        with pytest.raises(UnsupportedCapabilityError):
            await logs_only_adapter.query_metrics(MetricQuery(service='fn', service_selector='fn', window=_window()))
        with pytest.raises(UnsupportedCapabilityError):
            await logs_only_adapter.list_alerts(AlertQuery(service='fn', service_selector='fn', window=_window()))

        # Missing log group returns empty list instead of crashing
        missing_logs = await logs_only_adapter.query_logs(
            LogQuery(service='missing', service_selector='missing-fn', window=_window()),
        )
        assert missing_logs == []

        # Now run full investigate_window through MCP when DescribeAlarms is denied: logs + metrics succeed, alarm error is a warning
        app_cfg = AppConfig(
            backends={'aws_prod': BackendConfig(type='aws_cloudwatch', options={'region': 'us-east-1'})},
            services={
                'ledger-worker': ServiceConfig(
                    environment='production',
                    backends=[ServiceBackendBindingConfig(backend='aws_prod', service_selector='ledger-worker')],
                ),
            },
        )
        server = create_mcp_server(
            config=app_cfg,
            http_client=http_client,
            extra_builders={
                'aws_cloudwatch': lambda n, cfg, hc: AwsCloudWatchAdapter(
                    name=n,
                    config=cfg,
                    http_client=hc,
                    logs_client=logs_fake,
                    cloudwatch_client=cw_denied,
                ),
            },
        )
        async with Client(server) as client:
            overview = await client.call_tool('investigate_window', {'service': 'ledger-worker', 'window': '30m'})

    assert overview.is_error is not True
    data = overview.structured_content
    assert data is not None
    assert data['error_count'] == 2
    assert any(w['backend'] == 'aws_prod' and w['capability'] == 'alerts' for w in data['warnings'])


async def test_should_raise_typed_errors_on_missing_region_auth_and_query_failures() -> None:
    # Given
    logs_auth_fail = FakeLogsClient(fail_connectivity=FakeClientError('ExpiredTokenException', 'token expired'))
    logs_query_fail = FakeLogsClient(fail_query=FakeClientError('ThrottlingException', 'rate exceeded'))
    cw_query_fail = FakeCloudWatchClient(fail_metrics=FakeClientError('InternalServiceError', 'boom'))

    # When / Then
    with pytest.raises(ConfigurationError, match='region'):
        AwsCloudWatchAdapter(name='bad', config=BackendConfig(type='aws_cloudwatch', options={}), http_client=httpx.AsyncClient())

    async with httpx.AsyncClient() as http_client:
        auth_adapter = AwsCloudWatchAdapter(
            name='aws_auth',
            config=BackendConfig(type='aws_cloudwatch', options={'region': 'us-east-1'}),
            http_client=http_client,
            logs_client=logs_auth_fail,
            cloudwatch_client=cw_query_fail,
        )
        with pytest.raises(AdapterAuthenticationError):
            await auth_adapter.check_connectivity()
        with pytest.raises(AdapterQueryError):
            await auth_adapter.query_metrics(MetricQuery(service='fn', service_selector='fn', window=_window()))

        query_adapter = AwsCloudWatchAdapter(
            name='aws_err',
            config=BackendConfig(type='aws_cloudwatch', options={'region': 'us-east-1'}),
            http_client=http_client,
            logs_client=logs_query_fail,
            cloudwatch_client=cw_query_fail,
        )
        with pytest.raises(AdapterQueryError):
            await query_adapter.query_logs(LogQuery(service='fn', service_selector='fn', window=_window()))


def test_should_build_boto3_clients_with_optional_role_assumption(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given
    created_sessions: list[dict[str, Any]] = []
    created_clients: list[str] = []

    class FakeSts:
        def assume_role(self, *, RoleArn: str, RoleSessionName: str) -> dict[str, Any]:
            assert RoleArn.startswith('arn:aws:iam::')
            assert RoleSessionName == 'rootcause-mcp-readonly'
            return {
                'Credentials': {
                    'AccessKeyId': 'ASIAFAKE',
                    'SecretAccessKey': 'SECRETFAKE',
                    'SessionToken': 'TOKENFAKE',
                },
            }

    class FakeSession:
        def __init__(self, **kwargs: Any) -> None:
            created_sessions.append(kwargs)

        def client(self, service_name: str, **_kwargs: Any) -> Any:
            created_clients.append(service_name)
            return FakeSts() if service_name == 'sts' else {'service': service_name}

    class FakeConfig:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

    fake_boto3 = types.ModuleType('boto3')
    fake_boto3.Session = FakeSession  # type: ignore[attr-defined]
    fake_botocore = types.ModuleType('botocore')
    fake_botocore_cfg = types.ModuleType('botocore.config')
    fake_botocore_cfg.Config = FakeConfig  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, 'boto3', fake_boto3)
    monkeypatch.setitem(sys.modules, 'botocore', fake_botocore)
    monkeypatch.setitem(sys.modules, 'botocore.config', fake_botocore_cfg)

    # When
    logs_client, cw_client = build_boto3_clients(
        backend_name='aws_prod',
        region='sa-east-1',
        profile_name='readonly-profile',
        role_arn='arn:aws:iam::123456789012:role/ReadOnlyObservability',
    )

    # Then
    assert logs_client == {'service': 'logs'}
    assert cw_client == {'service': 'cloudwatch'}
    assert created_clients == ['sts', 'logs', 'cloudwatch']
    assert created_sessions[0]['profile_name'] == 'readonly-profile'
    assert created_sessions[1]['aws_session_token'] == 'TOKENFAKE'
