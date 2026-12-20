import json
from dataclasses import dataclass, field

from pydantic import BaseModel

from rootcause_mcp.common.enums import SpanStatus
from rootcause_mcp.common.settings import ResponseBudgetConfig
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.entities.metric import MetricSeries
from rootcause_mcp.domain.entities.trace import TraceSummary


@dataclass
class BudgetedList[T]:
    items: list[T] = field(default_factory=list)
    total_available: int = 0
    returned: int = 0
    truncated: bool = False


class ResponseBudgetService:
    def __init__(self, config: ResponseBudgetConfig) -> None:
        self.__config = config

    def trim_message(self, message: str) -> str:
        lines = message.splitlines()
        first_line = lines[0] if lines else message
        limit = self.__config.max_message_length
        if len(first_line) > limit:
            first_line = f'{first_line[: limit - 15]}... [truncated]'
        if len(lines) <= 1:
            return first_line
        trimmed_stack = self.trim_stacktrace('\n'.join(lines[1:]))
        return f'{first_line}\n{trimmed_stack}' if trimmed_stack else first_line

    def trim_stacktrace(self, stacktrace: str | None) -> str | None:
        if not stacktrace:
            return None
        lines = stacktrace.splitlines()
        max_lines = self.__config.max_stacktrace_lines
        if len(lines) <= max_lines:
            return '\n'.join(line[: self.__config.max_message_length] for line in lines)

        head_count = max(1, max_lines // 2)
        tail_count = max(1, max_lines - head_count)
        omitted = len(lines) - head_count - tail_count
        head = [line[: self.__config.max_message_length] for line in lines[:head_count]]
        tail = [line[: self.__config.max_message_length] for line in lines[-tail_count:]]
        return '\n'.join([*head, f'... ({omitted} frames omitted) ...', *tail])

    def budget_logs(self, entries: list[LogEntry], *, limit: int | None = None) -> BudgetedList[LogEntry]:
        trimmed = [entry.model_copy(update={'message': self.trim_message(entry.message)}) for entry in entries]
        return self.__apply_item_and_char_budget(trimmed, limit=limit)

    def budget_error_groups(self, groups: list[ErrorGroup], *, limit: int | None = None) -> BudgetedList[ErrorGroup]:
        trimmed = [
            group.model_copy(
                update={
                    'sample_message': self.trim_message(group.sample_message),
                    'sample_stacktrace': self.trim_stacktrace(group.sample_stacktrace),
                },
            )
            for group in groups
        ]
        return self.__apply_item_and_char_budget(trimmed, limit=limit)

    def downsample_metrics(
        self,
        series_list: list[MetricSeries],
        *,
        max_points_per_series: int = 30,
    ) -> tuple[list[MetricSeries], bool]:
        truncated = False
        compacted: list[MetricSeries] = []
        for series in series_list:
            pts = series.points
            if len(pts) <= max_points_per_series:
                compacted.append(series)
                continue
            truncated = True
            stride = max(1, len(pts) // max_points_per_series)
            sampled = pts[::stride][: max_points_per_series - 1]
            if pts[-1] not in sampled:
                sampled.append(pts[-1])
            compacted.append(series.model_copy(update={'points': sampled}))
        return compacted, truncated

    def budget_trace(
        self,
        trace_summary: TraceSummary,
        *,
        max_spans: int = 30,
        max_logs: int = 15,
    ) -> tuple[TraceSummary, bool]:
        truncated = False
        spans = trace_summary.spans
        if len(spans) > max_spans:
            truncated = True
            prioritized = sorted(
                spans,
                key=lambda s: (
                    1 if s.parent_span_id is None else 0,
                    1 if s.status == SpanStatus.ERROR else 0,
                    s.duration_ms,
                ),
                reverse=True,
            )[:max_spans]
            prioritized.sort(key=lambda s: s.start_time)
            spans = prioritized

        log_budget = self.budget_logs(trace_summary.correlated_logs, limit=max_logs)
        if log_budget.truncated:
            truncated = True

        updated = trace_summary.model_copy(
            update={
                'spans': spans,
                'correlated_logs': log_budget.items,
            },
        )
        return updated, truncated

    def __apply_item_and_char_budget[M: BaseModel](
        self,
        items: list[M],
        *,
        limit: int | None = None,
    ) -> BudgetedList[M]:
        total = len(items)
        effective_cap = min(limit, self.__config.max_items) if limit is not None else self.__config.max_items
        kept: list[M] = []
        used_chars = 0

        for item in items[:effective_cap]:
            serialized = json.dumps(item.model_dump(mode='json'), separators=(',', ':'))
            item_chars = len(serialized)
            if kept and (used_chars + item_chars) > self.__config.max_characters:
                break
            kept.append(item)
            used_chars += item_chars

        return BudgetedList(
            items=kept,
            total_available=total,
            returned=len(kept),
            truncated=len(kept) < total,
        )
