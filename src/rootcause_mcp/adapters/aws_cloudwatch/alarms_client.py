import asyncio
from datetime import datetime, UTC
from typing import Any

from rootcause_mcp.adapters.aws_cloudwatch.session import is_aws_auth_error
from rootcause_mcp.common.enums import AlertState, Severity
from rootcause_mcp.common.errors import AdapterAuthenticationError, AdapterQueryError
from rootcause_mcp.domain.contracts.telemetry_adapter import AlertQuery
from rootcause_mcp.domain.entities.alert import AlertItem
from rootcause_mcp.domain.entities.evidence import EvidenceRef

CW_STATE_MAP: dict[str, AlertState] = {
    'ALARM': AlertState.FIRING,
    'OK': AlertState.OK,
    'INSUFFICIENT_DATA': AlertState.PENDING,
}


class CloudWatchAlarmsClient:
    def __init__(
        self,
        *,
        backend_name: str,
        region: str,
        cw_client: Any,
        default_alarm_prefix: str | None = None,
    ) -> None:
        self.__backend_name = backend_name
        self.__region = region
        self.__cw_client = cw_client
        self.__default_alarm_prefix = default_alarm_prefix

    async def list_alerts(self, query: AlertQuery) -> list[AlertItem]:
        opts = query.binding_options
        kwargs: dict[str, Any] = {'MaxRecords': 50}
        if query.only_firing:
            kwargs['StateValue'] = 'ALARM'

        alarm_names = opts.get('alarm_names')
        alarm_prefix = opts.get('alarm_name_prefix', self.__default_alarm_prefix)
        if isinstance(alarm_names, list) and alarm_names:
            kwargs['AlarmNames'] = [str(name).strip() for name in alarm_names if str(name).strip()]
        elif isinstance(alarm_prefix, str) and alarm_prefix.strip():
            kwargs['AlarmNamePrefix'] = alarm_prefix.strip()
        elif query.service_selector and query.service_selector != '*':
            kwargs['AlarmNamePrefix'] = query.service_selector.strip()

        try:
            response = await asyncio.to_thread(self.__cw_client.describe_alarms, **kwargs)
        except Exception as exc:
            if is_aws_auth_error(exc):
                raise AdapterAuthenticationError(
                    self.__backend_name,
                    f'CloudWatch DescribeAlarms access denied: {exc}',
                ) from exc
            raise AdapterQueryError(
                self.__backend_name,
                f'CloudWatch DescribeAlarms failed: {exc}',
            ) from exc

        raw_alarms = response.get('MetricAlarms') or []
        console_url = f'https://{self.__region}.console.aws.amazon.com/cloudwatch/home?region={self.__region}#alarmsV2:'
        items: list[AlertItem] = []

        for alarm in raw_alarms:
            if not isinstance(alarm, dict):
                continue
            name = str(alarm.get('AlarmName') or '').strip()
            if not name:
                continue
            raw_state = str(alarm.get('StateValue') or 'OK').upper()
            state = CW_STATE_MAP.get(raw_state, AlertState.OK)
            if query.only_firing and state != AlertState.FIRING:
                continue

            raw_ts = alarm.get('StateUpdatedTimestamp')
            triggered_at = raw_ts.astimezone(UTC) if isinstance(raw_ts, datetime) else None
            severity = Severity.CRITICAL if state == AlertState.FIRING else Severity.WARNING
            threshold_raw = alarm.get('Threshold')
            threshold = float(threshold_raw) if isinstance(threshold_raw, int | float) else None

            items.append(
                AlertItem(
                    alert_id=str(alarm.get('AlarmArn') or name),
                    name=name,
                    service=query.service,
                    backend=self.__backend_name,
                    state=state,
                    severity=severity,
                    triggered_at=triggered_at,
                    summary=str(alarm.get('StateReason') or alarm.get('AlarmDescription') or '').strip() or None,
                    metric_name=str(alarm['MetricName']) if alarm.get('MetricName') else None,
                    threshold=threshold,
                    evidence=EvidenceRef(
                        backend=self.__backend_name,
                        timestamp=triggered_at,
                        evidence_id=name,
                        deep_link=console_url,
                        query_hint=kwargs.get('AlarmNamePrefix') or name,
                    ),
                ),
            )

        return items
