import re
from dataclasses import dataclass, field
from typing import Any

from rootcause_mcp.common.enums import Severity
from rootcause_mcp.common.settings import NoiseFilterConfig
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.services.log_template_service import LogTemplateService


@dataclass
class FilteredLogsResult:
    entries: list[LogEntry] = field(default_factory=list)
    dropped_noise_count: int = 0
    deduplicated_count: int = 0


class NoiseFilterService:
    def __init__(
        self,
        config: NoiseFilterConfig,
        template_service: LogTemplateService,
    ) -> None:
        self.__config = config
        self.__template_service = template_service
        self.__drop_regexes = [re.compile(pattern) for pattern in config.drop_patterns]
        self.__redact_regexes = [re.compile(pattern) for pattern in config.redact_patterns]

    def redact_text(self, text: str) -> str:
        redacted = text
        for regex in self.__redact_regexes:
            if regex.groups >= 1:
                redacted = regex.sub(r'\1[REDACTED]', redacted)
            else:
                redacted = regex.sub('[REDACTED]', redacted)
        return redacted

    def redact_attributes(self, attributes: dict[str, Any]) -> dict[str, Any]:
        if not attributes:
            return {}
        cleaned: dict[str, Any] = {}
        for key, value in attributes.items():
            if any(token in key.lower() for token in ('secret', 'password', 'token', 'api_key', 'apikey', 'authorization')):
                cleaned[key] = '[REDACTED]'
            elif isinstance(value, str):
                cleaned[key] = self.redact_text(value)
            else:
                cleaned[key] = value
        return cleaned

    def sanitize_error_group(self, group: ErrorGroup) -> ErrorGroup:
        return group.model_copy(
            update={
                'title': self.redact_text(group.title),
                'template': self.redact_text(group.template),
                'sample_message': self.redact_text(group.sample_message),
                'sample_stacktrace': self.redact_text(group.sample_stacktrace) if group.sample_stacktrace else None,
            },
        )

    def filter_logs(
        self,
        entries: list[LogEntry],
        *,
        min_severity: Severity | None = None,
        include_noise: bool = False,
        deduplicate: bool | None = None,
    ) -> FilteredLogsResult:
        threshold = min_severity if min_severity is not None else self.__config.min_severity
        should_deduplicate = self.__config.deduplicate_templates if deduplicate is None else deduplicate

        kept: list[LogEntry] = []
        dropped_count = 0

        for entry in entries:
            if not entry.severity.meets_threshold(threshold):
                dropped_count += 1
                continue

            # Never drop ERROR/CRITICAL lines via noise patterns so failing health endpoints remain visible.
            if not include_noise and not entry.severity.meets_threshold(Severity.ERROR):
                if any(regex.search(entry.message) for regex in self.__drop_regexes):
                    dropped_count += 1
                    continue

            redacted_msg = self.redact_text(entry.message)
            redacted_attrs = self.redact_attributes(entry.attributes)
            template = self.__template_service.normalize_template(redacted_msg)
            trace_id = entry.trace_id or self.__template_service.extract_trace_id(redacted_msg)

            kept.append(
                entry.model_copy(
                    update={
                        'message': redacted_msg,
                        'attributes': redacted_attrs,
                        'template': template,
                        'trace_id': trace_id,
                    },
                ),
            )

        if not should_deduplicate:
            kept.sort(key=lambda item: item.timestamp, reverse=True)
            return FilteredLogsResult(entries=kept, dropped_noise_count=dropped_count, deduplicated_count=0)

        grouped: dict[tuple[str, str, Severity, str], LogEntry] = {}
        dedup_count = 0

        for entry in sorted(kept, key=lambda item: item.timestamp, reverse=True):
            tpl = entry.template or self.__template_service.normalize_template(entry.message)
            key = (entry.service, entry.backend, entry.severity, tpl)
            existing = grouped.get(key)
            if existing is None:
                grouped[key] = entry
            else:
                dedup_count += entry.repeat_count
                grouped[key] = existing.model_copy(
                    update={
                        'repeat_count': existing.repeat_count + entry.repeat_count,
                        'trace_id': existing.trace_id or entry.trace_id,
                    },
                )

        deduped_entries = sorted(grouped.values(), key=lambda item: item.timestamp, reverse=True)
        return FilteredLogsResult(
            entries=deduped_entries,
            dropped_noise_count=dropped_count,
            deduplicated_count=dedup_count,
        )
