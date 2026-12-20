from datetime import datetime, timedelta, UTC
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from typer.testing import CliRunner

from rootcause_mcp.adapters.lgtm.adapter import LgtmAdapter
from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError
from rootcause_mcp.common.settings import BackendConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import DeploymentQuery, ErrorGroupQuery, LogQuery, MetricQuery
from rootcause_mcp.presentation.cli.main import app


@pytest.mark.parametrize(('status_code', 'exc_cls'), [(401, AdapterAuthenticationError), (500, AdapterQueryError)])
async def test_should_raise_typed_adapter_errors_when_lgtm_upstreams_return_auth_or_server_failures(
    status_code: int,
    exc_cls: type[Exception],
) -> None:
    # Given
    transport = httpx.MockTransport(lambda _req: httpx.Response(status_code, text='upstream failure'))
    cfg = BackendConfig(type='lgtm')
    now = datetime(2026, 6, 15, 14, 30, 0, tzinfo=UTC)
    window = TimeWindow(start=now - timedelta(minutes=30), end=now)

    async with httpx.AsyncClient(transport=transport) as client:
        sut = LgtmAdapter('broken_lgtm', cfg, client)

        # When / Then
        with pytest.raises(exc_cls):
            await sut.query_logs(
                LogQuery(
                    service='checkout-service',
                    service_selector='checkout-service',
                    window=window,
                    trace_id='abcd1234abcd1234',
                    query_text='PaymentSigningKeyError',
                ),
            )
        with pytest.raises(exc_cls):
            await sut.query_metrics(
                MetricQuery(service='checkout-service', service_selector='checkout-service', window=window),
            )
        with pytest.raises(exc_cls):
            await sut.list_deployments(
                DeploymentQuery(service='checkout-service', service_selector='checkout-service', window=window),
            )
        with pytest.raises(exc_cls):
            await sut.get_trace('4bf92f3577b34da6a3ce929d0e0e4736', window=window)


async def test_should_search_tempo_error_traces_when_grouped_error_logs_have_no_trace_id() -> None:
    # Given
    now_ns = int(datetime(2026, 6, 15, 14, 20, 0, tzinfo=UTC).timestamp() * 1_000_000_000)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/loki/api/v1/query_range':
            return httpx.Response(
                200,
                json={
                    'data': {
                        'result': [
                            {
                                'stream': {'service_name': 'checkout-service'},
                                'values': [[str(now_ns), '[ERROR] Uncorrelated crash without trace token']],
                            },
                        ],
                    },
                },
            )
        if request.url.path == '/api/search':
            return httpx.Response(200, json={'traces': [{'traceID': 'AABBCCDD11223344AABBCCDD11223344'}]})
        if request.url.path == '/api/annotations':
            return httpx.Response(
                200,
                json=[{'id': 1, 'time': 1781532000000, 'tags': ['deployment'], 'text': 'Released v2.0.1 commit:1234567'}],
            )
        return httpx.Response(200, json={})

    now = datetime(2026, 6, 15, 14, 30, 0, tzinfo=UTC)
    window = TimeWindow(start=now - timedelta(hours=1), end=now)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        sut = LgtmAdapter('local_lgtm', BackendConfig(type='lgtm'), client)

        # When
        groups = await sut.query_error_groups(
            ErrorGroupQuery(service='checkout-service', service_selector='checkout-service', window=window),
        )
        deployments = await sut.list_deployments(
            DeploymentQuery(service='checkout-service', service_selector='checkout-service', window=window),
        )

    # Then
    assert groups[0].sample_trace_id == 'aabbccdd11223344aabbccdd11223344'
    assert deployments[0].version == 'v2.0.1'
    assert deployments[0].commit_sha == '1234567'


def test_should_handle_cli_serve_and_doctor_commands_cleanly(tmp_path: Path) -> None:
    # Given
    runner = CliRunner()
    missing_cfg = tmp_path / 'missing.yaml'

    # When
    serve_bad = runner.invoke(app, ['serve', '--config', str(missing_cfg)])
    doctor_bad = runner.invoke(app, ['doctor', '--config', str(missing_cfg)])

    with patch('rootcause_mcp.presentation.cli.main.create_mcp_server') as mock_create_srv:
        fake_server = MagicMock()
        mock_create_srv.return_value = fake_server
        serve_ok = runner.invoke(app, ['--config', 'config.example.yaml'])

    with patch('rootcause_mcp.presentation.cli.main._check_all_backends', return_value=([('local_lgtm', True, 'ok')], True)):
        doctor_ok = runner.invoke(app, ['doctor', '--config', 'config.example.yaml'])

    # Then
    assert serve_bad.exit_code == 1
    assert doctor_bad.exit_code == 1
    assert serve_ok.exit_code == 0
    fake_server.run.assert_called_once_with(transport='stdio')
    assert doctor_ok.exit_code == 0
    assert '[OK] local_lgtm' in doctor_ok.stdout
