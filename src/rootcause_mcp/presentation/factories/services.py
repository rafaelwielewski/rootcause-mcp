from functools import lru_cache

from rootcause_mcp.common.settings import AppConfig, NoiseFilterConfig, ResponseBudgetConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import TelemetryAdapter
from rootcause_mcp.domain.services.fan_out_service import FanOutService
from rootcause_mcp.domain.services.log_template_service import LogTemplateService
from rootcause_mcp.domain.services.noise_filter_service import NoiseFilterService
from rootcause_mcp.domain.services.response_budget_service import ResponseBudgetService


@lru_cache
def build_log_template_service() -> LogTemplateService:
    from rootcause_mcp.domain.services.log_template_service import LogTemplateService as ServiceCls

    return ServiceCls()


def build_fan_out_service(config: AppConfig, adapters: dict[str, TelemetryAdapter]) -> FanOutService:
    from rootcause_mcp.domain.services.fan_out_service import FanOutService as ServiceCls

    return ServiceCls(config=config, adapters=adapters)


def build_noise_filter_service(config: NoiseFilterConfig) -> NoiseFilterService:
    from rootcause_mcp.domain.services.noise_filter_service import NoiseFilterService as ServiceCls

    return ServiceCls(config=config, template_service=build_log_template_service())


def build_response_budget_service(config: ResponseBudgetConfig) -> ResponseBudgetService:
    from rootcause_mcp.domain.services.response_budget_service import ResponseBudgetService as ServiceCls

    return ServiceCls(config=config)
