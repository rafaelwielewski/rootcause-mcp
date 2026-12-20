from datetime import datetime, timedelta, UTC

from rootcause_mcp.common.enums import SpanStatus
from rootcause_mcp.common.settings import ResponseBudgetConfig
from rootcause_mcp.domain.entities.metric import MetricPoint
from rootcause_mcp.domain.entities.trace import SpanNode
from rootcause_mcp.domain.services.response_budget_service import ResponseBudgetService
from tests.fixtures.stubs import error_group_stub, log_entry_stub, metric_series_stub, trace_summary_stub


def test_should_trim_long_messages_and_preserve_head_and_tail_stacktrace_frames() -> None:
    # Given
    cfg = ResponseBudgetConfig(max_items=5, max_characters=900, max_stacktrace_lines=4, max_message_length=60)
    sut = ResponseBudgetService(config=cfg)
    long_stack = '\n'.join(f'  File "module_{i}.py", line {i}, in call_{i}' for i in range(10))
    multiline_msg = f'{"A" * 90}\n{long_stack}'

    # When
    trimmed_msg = sut.trim_message(multiline_msg)
    budgeted_logs = sut.budget_logs([log_entry_stub(message=multiline_msg) for _ in range(6)])
    budgeted_groups = sut.budget_error_groups(
        [error_group_stub(sample_stacktrace=long_stack) for _ in range(4)],
        limit=2,
    )

    # Then
    assert '... [truncated]' in trimmed_msg
    assert '... (6 frames omitted) ...' in trimmed_msg
    assert 'module_0.py' in trimmed_msg
    assert 'module_9.py' in trimmed_msg
    assert budgeted_logs.truncated is True
    assert budgeted_logs.returned < 6
    assert budgeted_groups.returned <= 2
    assert budgeted_groups.truncated is True


def test_should_downsample_dense_metrics_and_prioritize_error_and_root_spans_in_traces() -> None:
    # Given
    sut = ResponseBudgetService(config=ResponseBudgetConfig())
    base_ts = datetime(2026, 6, 15, 14, 0, 0, tzinfo=UTC)
    dense_points = [MetricPoint(timestamp=base_ts + timedelta(seconds=i * 10), value=float(i)) for i in range(50)]
    dense_series = metric_series_stub(points=dense_points)

    spans = [
        SpanNode(
            span_id=f'span-{i:02d}',
            parent_span_id=None if i == 0 else 'span-00',
            service='checkout-service',
            operation=f'op-{i}',
            start_time=base_ts + timedelta(milliseconds=i * 5),
            duration_ms=10.0 if i != 9 else 500.0,
            status=SpanStatus.ERROR if i == 7 else SpanStatus.OK,
        )
        for i in range(12)
    ]
    large_trace = trace_summary_stub(
        span_count=12,
        spans=spans,
        correlated_logs=[log_entry_stub() for _ in range(20)],
    )

    # When
    compacted_metrics, metric_truncated = sut.downsample_metrics([dense_series], max_points_per_series=10)
    compacted_trace, trace_truncated = sut.budget_trace(large_trace, max_spans=5, max_logs=4)

    # Then
    assert metric_truncated is True
    assert len(compacted_metrics[0].points) <= 10
    assert compacted_metrics[0].points[-1] == dense_points[-1]

    assert trace_truncated is True
    kept_span_ids = {s.span_id for s in compacted_trace.spans}
    assert 'span-00' in kept_span_ids
    assert 'span-07' in kept_span_ids
    assert 'span-09' in kept_span_ids
    assert len(compacted_trace.correlated_logs) == 4
