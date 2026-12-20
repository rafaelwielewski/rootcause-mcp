from functools import lru_cache

from rootcause_mcp.common.settings import AppConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import TelemetryAdapter
from rootcause_mcp.domain.services.fan_out_service import FanOutService
from rootcause_mcp.domain.services.log_template_service import LogTemplateService


@lru_cache
def build_log_template_service() -> LogTemplateService:
    from rootcause_mcp.domain.services.log_template_service import LogTemplateService as ServiceCls

    return ServiceCls()


def build_fan_out_service(config: AppConfig, adapters: dict[str, TelemetryAdapter]) -> FanOutService:
    from rootcause_mcp.domain.services.fan_out_service import FanOutService as ServiceCls

    return ServiceCls(config=config, adapters=adapters)
