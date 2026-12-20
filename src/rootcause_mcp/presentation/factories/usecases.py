from rootcause_mcp.domain.services.fan_out_service import FanOutService
from rootcause_mcp.domain.services.noise_filter_service import NoiseFilterService
from rootcause_mcp.domain.services.response_budget_service import ResponseBudgetService
from rootcause_mcp.domain.usecases.inspect_trace import InspectTraceUsecase
from rootcause_mcp.domain.usecases.investigate_window import InvestigateWindowUsecase
from rootcause_mcp.domain.usecases.list_deployments import ListDeploymentsUsecase
from rootcause_mcp.domain.usecases.list_error_groups import ListErrorGroupsUsecase
from rootcause_mcp.domain.usecases.list_services import ListServicesUsecase
from rootcause_mcp.domain.usecases.query_metrics import QueryMetricsUsecase
from rootcause_mcp.domain.usecases.search_logs import SearchLogsUsecase


def build_list_services_usecase(fan_out_service: FanOutService) -> ListServicesUsecase:
    from rootcause_mcp.domain.usecases.list_services import ListServicesUsecase as UsecaseCls

    return UsecaseCls(fan_out_service=fan_out_service)


def build_list_deployments_usecase(fan_out_service: FanOutService) -> ListDeploymentsUsecase:
    from rootcause_mcp.domain.usecases.list_deployments import ListDeploymentsUsecase as UsecaseCls

    return UsecaseCls(fan_out_service=fan_out_service)


def build_investigate_window_usecase(
    fan_out_service: FanOutService,
    noise_filter_service: NoiseFilterService,
    budget_service: ResponseBudgetService,
) -> InvestigateWindowUsecase:
    from rootcause_mcp.domain.usecases.investigate_window import InvestigateWindowUsecase as UsecaseCls
    from rootcause_mcp.presentation.factories.services import build_log_template_service

    return UsecaseCls(
        fan_out_service=fan_out_service,
        template_service=build_log_template_service(),
        noise_filter_service=noise_filter_service,
        budget_service=budget_service,
    )


def build_search_logs_usecase(
    fan_out_service: FanOutService,
    noise_filter_service: NoiseFilterService,
    budget_service: ResponseBudgetService,
) -> SearchLogsUsecase:
    from rootcause_mcp.domain.usecases.search_logs import SearchLogsUsecase as UsecaseCls

    return UsecaseCls(
        fan_out_service=fan_out_service,
        noise_filter_service=noise_filter_service,
        budget_service=budget_service,
    )


def build_list_error_groups_usecase(
    fan_out_service: FanOutService,
    noise_filter_service: NoiseFilterService,
    budget_service: ResponseBudgetService,
) -> ListErrorGroupsUsecase:
    from rootcause_mcp.domain.usecases.list_error_groups import ListErrorGroupsUsecase as UsecaseCls
    from rootcause_mcp.presentation.factories.services import build_log_template_service

    return UsecaseCls(
        fan_out_service=fan_out_service,
        template_service=build_log_template_service(),
        noise_filter_service=noise_filter_service,
        budget_service=budget_service,
    )


def build_query_metrics_usecase(
    fan_out_service: FanOutService,
    budget_service: ResponseBudgetService,
) -> QueryMetricsUsecase:
    from rootcause_mcp.domain.usecases.query_metrics import QueryMetricsUsecase as UsecaseCls

    return UsecaseCls(
        fan_out_service=fan_out_service,
        budget_service=budget_service,
    )


def build_inspect_trace_usecase(
    fan_out_service: FanOutService,
    noise_filter_service: NoiseFilterService,
    budget_service: ResponseBudgetService,
) -> InspectTraceUsecase:
    from rootcause_mcp.domain.usecases.inspect_trace import InspectTraceUsecase as UsecaseCls

    return UsecaseCls(
        fan_out_service=fan_out_service,
        noise_filter_service=noise_filter_service,
        budget_service=budget_service,
    )
